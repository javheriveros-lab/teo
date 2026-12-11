"""Operación del canal de WhatsApp de TEO desde la terminal (o desde Claude Code).

Comandos (desde la raíz del proyecto; leen .env si existe, sin imprimir secretos):

  python tools/teo_whatsapp.py env
      Variables requeridas/recomendadas, formatos inválidos y plantillas que usa el código. Sin red.

  python tools/teo_whatsapp.py meta
      Contra la Graph API (solo lectura): número (nombre verificado, calidad, registro en Cloud API),
      suscripción del webhook de la WABA y estado de cada plantilla del código (aprobada / falta / es_MX).

  python tools/teo_whatsapp.py send --to 5255XXXXXXXX --text "Prueba TEO"
  python tools/teo_whatsapp.py send --to 5255XXXXXXXX --template teo_turnos_pendientes --params "Belén,3"
      Envío REAL de prueba. Solo a TEO_TEST_NUMBERS o a números del equipo (*_PHONE); a cualquier otro número
      exige --confirmo-cliente. --dry-run muestra el payload sin enviar.

  python tools/teo_whatsapp.py simulate --text "hola" [--from 5215500000000] [--url http://127.0.0.1:8000/webhook]
      Manda al servidor LOCAL un webhook con la forma exacta de Meta y firmado con WHATSAPP_APP_SECRET.
      Úsalo con DB_DIR apuntando a una carpeta de pruebas. Rechaza URLs no locales salvo --permitir-remoto.

  python tools/teo_whatsapp.py verify [--url http://127.0.0.1:8000/webhook]
      Prueba el handshake GET (hub.verify_token) igual que Meta al configurar el webhook.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import channel_config as cc  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

GRAPH = "https://graph.facebook.com"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Carga .env sin sobrescribir variables ya definidas. No imprime nada."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def graph_version() -> str:
    return env("META_GRAPH_API_VERSION", "v21.0")


# ---------- env ----------
def cmd_env(_args) -> int:
    report = cc.check_env()
    icons = {"ok": "✔", "aviso": "!", "error": "✘"}
    print(cc.summary_line(report))
    for lvl, name, msg in report:
        detail = ""
        if lvl == "ok" and name in ("WHATSAPP_TOKEN", "WHATSAPP_APP_SECRET", "OPENROUTER_API_KEY", "WEBHOOK_VERIFY_TOKEN"):
            detail = f" [{cc.mask_secret(env(name))}]"
        print(f"  {icons[lvl]} {name}: {msg}{detail}")
    templates = cc.discover_templates(ROOT)
    print(f"\nPlantillas que usa el código ({len(templates)}): " + ", ".join(sorted(templates)))
    print(f"Números de prueba permitidos para 'send': {len(cc.test_numbers())} "
          f"({', '.join(cc.mask_phone(n) for n in sorted(cc.test_numbers())) or 'ninguno'})")
    return 1 if any(lvl == "error" for lvl, *_ in report) else 0


# ---------- meta ----------
def _get(client, path: str, **params):
    r = client.get(f"{GRAPH}/{graph_version()}/{path}", params=params,
                   headers={"Authorization": f"Bearer {env('WHATSAPP_TOKEN')}"})
    data = r.json() if r.headers.get("content-type", "").startswith(("application/json", "text/javascript")) else {}
    if r.status_code >= 400:
        err = data.get("error", {})
        hint = {190: "token vencido o inválido: genera uno permanente (usuario del sistema)",
                100: "ID incorrecto o sin permiso para ese recurso",
                10: "al token le falta el permiso whatsapp_business_management/messaging"}.get(err.get("code"), "")
        raise RuntimeError(f"{r.status_code} código {err.get('code')}: {err.get('message', r.text[:200])}"
                           + (f" → {hint}" if hint else ""))
    return data


def cmd_meta(_args) -> int:
    import httpx

    problems = 0
    if not env("WHATSAPP_TOKEN") or not env("PHONE_NUMBER_ID"):
        print("✘ Faltan WHATSAPP_TOKEN o PHONE_NUMBER_ID (corre primero: env)")
        return 1
    with httpx.Client(timeout=20.0) as client:
        print("## Número de WhatsApp Business")
        try:
            n = _get(client, env("PHONE_NUMBER_ID"), fields="display_phone_number,verified_name,name_status,"
                     "code_verification_status,quality_rating,platform_type,throughput,status")
            print(f"  ✔ {n.get('verified_name')} ({cc.mask_phone(n.get('display_phone_number'))})")
            print(f"    nombre: {n.get('name_status')} · verificación: {n.get('code_verification_status')} · "
                  f"calidad: {n.get('quality_rating')} · estado: {n.get('status')}")
            if n.get("platform_type") != "CLOUD_API":
                problems += 1
                print(f"  ✘ platform_type={n.get('platform_type')}: el número no está registrado en Cloud API "
                      f"(POST /{{PHONE_NUMBER_ID}}/register con un PIN de 6 dígitos)")
            if n.get("quality_rating") in ("RED", "YELLOW"):
                problems += 1
                print("  ! Calidad baja: Meta puede limitar envíos; revisa bloqueos/reportes recientes")
        except RuntimeError as e:
            print(f"  ✘ {e}")
            return 1

        waba = env("WHATSAPP_BUSINESS_ACCOUNT_ID")
        if not waba:
            print("\n! Sin WHATSAPP_BUSINESS_ACCOUNT_ID: no se pueden revisar webhook ni plantillas")
            return 1
        print("\n## Webhook (apps suscritas a la WABA)")
        try:
            apps = _get(client, f"{waba}/subscribed_apps").get("data", [])
            if apps:
                for a in apps:
                    info = a.get("whatsapp_business_api_data", a)
                    print(f"  ✔ app suscrita: {info.get('name') or info.get('id')}")
            else:
                problems += 1
                print(f"  ✘ Ninguna app suscrita: los mensajes no llegarán. POST /{waba}/subscribed_apps")
        except RuntimeError as e:
            problems += 1
            print(f"  ✘ {e}")

        print("\n## Plantillas")
        try:
            remote = _get(client, f"{waba}/message_templates", fields="name,status,language,category",
                          limit=250).get("data", [])
        except RuntimeError as e:
            print(f"  ✘ {e}")
            return 1
        by_name: dict[str, list] = {}
        for t in remote:
            by_name.setdefault(t["name"], []).append(t)
        for name, source in sorted(cc.discover_templates(ROOT).items()):
            versions = by_name.get(name, [])
            es_mx = [t for t in versions if t.get("language") == "es_MX"]
            if not versions:
                problems += 1
                print(f"  ✘ {name} ({source}): NO existe en Meta")
            elif not es_mx:
                problems += 1
                langs = ", ".join(t.get("language", "?") for t in versions)
                print(f"  ✘ {name}: existe en {langs} pero el código la envía en es_MX")
            elif es_mx[0].get("status") != "APPROVED":
                problems += 1
                print(f"  ✘ {name}: estado {es_mx[0].get('status')} (debe estar APPROVED)")
            else:
                print(f"  ✔ {name} · {es_mx[0].get('category')}")
    print(f"\n{'Todo en orden.' if not problems else f'{problems} punto(s) por revisar.'}")
    return 1 if problems else 0


# ---------- send ----------
def build_send_payload(to: str, text: str | None, template: str | None, params: list[str]) -> dict:
    to = re.sub(r"\D", "", to)
    if template:
        return {"messaging_product": "whatsapp", "to": to, "type": "template",
                "template": {"name": template, "language": {"code": "es_MX"},
                             "components": [{"type": "body",
                                             "parameters": [{"type": "text", "text": p} for p in params]}]}}
    return {"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text or ""}}


def send_allowed(to: str, confirmed_customer: bool, env_map=None) -> bool:
    return confirmed_customer or re.sub(r"\D", "", to)[-10:] in cc.test_numbers(env_map)


def cmd_send(args) -> int:
    if not args.text and not args.template:
        print("✘ Indica --text o --template")
        return 2
    if not send_allowed(args.to, args.confirmo_cliente):
        print(f"✘ {cc.mask_phone(args.to)} no está en TEO_TEST_NUMBERS ni es del equipo. "
              "Para un cliente real agrega --confirmo-cliente.")
        return 2
    params = [p.strip() for p in (args.params or "").split(",") if p.strip()]
    payload = build_send_payload(args.to, args.text, args.template, params)
    if args.dry_run:
        shown = dict(payload, to=cc.mask_phone(payload["to"]))
        print(json.dumps(shown, ensure_ascii=False, indent=2))
        return 0
    import httpx

    url = f"{GRAPH}/{graph_version()}/{env('PHONE_NUMBER_ID')}/messages"
    r = httpx.post(url, json=payload, timeout=20.0,
                   headers={"Authorization": f"Bearer {env('WHATSAPP_TOKEN')}"})
    if r.status_code >= 400:
        err = r.json().get("error", {}) if r.headers.get("content-type", "").startswith("application/json") else {}
        hint = {131047: "pasaron más de 24 h desde el último mensaje del usuario: usa una plantilla",
                132001: "la plantilla no existe en es_MX o no está aprobada",
                132000: "número de parámetros distinto al de la plantilla",
                131030: "número no permitido (en modo prueba, agrégalo a la lista de destinatarios en Meta)"}
        print(f"✘ {r.status_code} código {err.get('code')}: {err.get('message', r.text[:200])}"
              + (f" → {hint[err.get('code')]}" if err.get("code") in hint else ""))
        return 1
    print(f"✔ Enviado a {cc.mask_phone(args.to)} · id {r.json().get('messages', [{}])[0].get('id', '?')}")
    return 0


# ---------- simulate / verify ----------
def build_inbound_payload(sender: str, text: str, name: str = "Prueba TEO") -> dict:
    """Payload con la misma forma que manda Meta para un mensaje de texto entrante."""
    sender = re.sub(r"\D", "", sender)
    return {"object": "whatsapp_business_account", "entry": [{
        "id": env("WHATSAPP_BUSINESS_ACCOUNT_ID", "0"), "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "0", "phone_number_id": env("PHONE_NUMBER_ID", "0")},
            "contacts": [{"profile": {"name": name}, "wa_id": sender}],
            "messages": [{"from": sender, "id": f"wamid.SIM{uuid.uuid4().hex}", "timestamp": str(int(time.time())),
                          "type": "text", "text": {"body": text}}],
        }}]}]}


def sign(raw: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def _check_local(url: str, allow_remote: bool) -> bool:
    if urlparse(url).hostname in LOCAL_HOSTS or allow_remote:
        return True
    print(f"✘ {url} no es local. Para no meter mensajes falsos en producción se exige --permitir-remoto.")
    return False


def cmd_simulate(args) -> int:
    if not _check_local(args.url, args.permitir_remoto):
        return 2
    import httpx

    raw = json.dumps(build_inbound_payload(args.from_, args.text)).encode()
    headers = {"Content-Type": "application/json"}
    if env("WHATSAPP_APP_SECRET"):
        headers["X-Hub-Signature-256"] = sign(raw, env("WHATSAPP_APP_SECRET"))
    r = httpx.post(args.url, content=raw, headers=headers, timeout=15.0)
    firmado = "firmado" if "X-Hub-Signature-256" in headers else "sin firma (no hay WHATSAPP_APP_SECRET)"
    print(f"{'✔' if r.status_code == 200 else '✘'} {r.status_code} {r.text[:120]} · {firmado} · "
          f"de {cc.mask_phone(args.from_)}. La respuesta de TEO aparece en los logs del servidor.")
    return 0 if r.status_code == 200 else 1


def cmd_verify(args) -> int:
    if not _check_local(args.url, args.permitir_remoto):
        return 2
    import httpx

    challenge = uuid.uuid4().hex[:8]
    r = httpx.get(args.url, timeout=15.0, params={"hub.mode": "subscribe", "hub.challenge": challenge,
                                                  "hub.verify_token": env("WEBHOOK_VERIFY_TOKEN")})
    ok = r.status_code == 200 and r.text == challenge
    print(f"{'✔ Handshake correcto' if ok else '✘ Handshake falló'} ({r.status_code})")
    return 0 if ok else 1


def main(argv=None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(description="Operación del canal de WhatsApp de TEO")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("env").set_defaults(fn=cmd_env)
    sub.add_parser("meta").set_defaults(fn=cmd_meta)
    s = sub.add_parser("send")
    s.add_argument("--to", required=True)
    s.add_argument("--text")
    s.add_argument("--template")
    s.add_argument("--params", help="parámetros de la plantilla separados por coma")
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--confirmo-cliente", action="store_true")
    s.set_defaults(fn=cmd_send)
    for name, fn in (("simulate", cmd_simulate), ("verify", cmd_verify)):
        q = sub.add_parser(name)
        q.add_argument("--url", default="http://127.0.0.1:8000/webhook")
        q.add_argument("--permitir-remoto", action="store_true")
        if name == "simulate":
            q.add_argument("--text", required=True)
            q.add_argument("--from", dest="from_", default="5215500000000")
        q.set_defaults(fn=fn)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
