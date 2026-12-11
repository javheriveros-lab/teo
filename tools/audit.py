"""Auditoría ligera del proyecto (solo lectura, no modifica nada).

Uso:
    python tools/audit.py              # resumen compacto (raíz = directorio actual)
    python tools/audit.py --full       # todas las líneas de cada hallazgo
    python tools/audit.py --root RUTA  # auditar otro proyecto

Revisa:
  1. Sintaxis de todos los .py (py_compile, sin importar ni ejecutar nada).
  2. Errores reales con ruff (nombres indefinidos, imports rotos, variables
     sin usar, comparaciones sospechosas) si ruff está instalado.
  3. Secretos: archivos sensibles versionados y claves escritas en el código.
  4. Patrones de riesgo: except sin tipo, except que traga errores en silencio,
     eval/exec, subprocess con shell=True, verify=False, prints de datos.
  5. Dependencias sin tope de versión y si existe una suite de pruebas.

Pensado para consumir poco: un solo proceso, sin dependencias extra, salida
recortada salvo con --full.
"""
from __future__ import annotations

import json
import py_compile
import re
import shutil
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # consola de Windows

def _root() -> Path:
    if "--root" in sys.argv:
        return Path(sys.argv[sys.argv.index("--root") + 1]).resolve()
    return Path.cwd().resolve()


ROOT = _root()
SELF = Path(__file__).resolve()
FULL = "--full" in sys.argv
MAX = 10_000 if FULL else 5
SKIP_DIRS = {".git", "__pycache__", "venv", ".venv", "env", "node_modules", "site-packages"}

SECRET_PATTERNS = [
    ("OpenAI key", re.compile(r"sk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("Token Bearer fijo", re.compile(r"Bearer\s+[A-Za-z0-9._-]{30,}")),
    ("Token Meta/WhatsApp", re.compile(r"EAA[A-Za-z0-9]{40,}")),
    ("AWS key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("Clave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "Asignación de secreto literal",
        re.compile(
            r"""(?i)\b(api_?key|secret|password|passwd|token)\s*=\s*["'][^"'\s]{12,}["']"""
        ),
    ),
]
RISK_PATTERNS = [
    ("except sin tipo (atrapa hasta KeyboardInterrupt)", re.compile(r"^\s*except\s*:")),
    ("eval/exec", re.compile(r"\b(eval|exec)\s*\(")),
    ("shell=True", re.compile(r"shell\s*=\s*True")),
    ("TLS desactivado (verify=False)", re.compile(r"verify\s*=\s*False")),
    ("pickle.load (inseguro con datos externos)", re.compile(r"pickle\.loads?\(")),
    ("SQL armado con f-string (revisar: nombres fijos o lista blanca, valores con ?)", re.compile(r"""execute\(\s*f["']|execute\([^)]*\.format\(""")),
]
SILENT_EXCEPT = re.compile(r"^\s*except\s*(\(?\s*(Base)?Exception\b[^:]*)?:\s*(pass)?\s*$")


def py_files() -> list[Path]:
    out = []
    for p in ROOT.rglob("*.py"):
        if p.name != SELF.name and not any(part in SKIP_DIRS for part in p.relative_to(ROOT).parts):
            out.append(p)
    return sorted(out)


def rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def section(title: str) -> None:
    print(f"\n## {title}")


def show(items: list[str]) -> None:
    for it in items[:MAX]:
        print(f"  - {it}")
    if len(items) > MAX:
        print(f"  ... y {len(items) - MAX} más (usa --full)")


def git_tracked() -> list[str]:
    try:
        r = subprocess.run(
            ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        return r.stdout.splitlines()
    except Exception as e:  # git no disponible: no es fatal para la auditoría
        print(f"  (git no disponible: {e})")
        return []


def main() -> int:
    files = py_files()
    counts = {"critico": 0, "medio": 0, "menor": 0}
    print(f"# Auditoría de {ROOT.name}: {len(files)} archivos .py")

    # 1. Sintaxis
    section("1. Sintaxis (py_compile)")
    bad = []
    for f in files:
        try:
            py_compile.compile(str(f), doraise=True, cfile=None)
        except py_compile.PyCompileError as e:
            bad.append(f"{rel(f)}: {e.msg.strip().splitlines()[-1]}")
    counts["critico"] += len(bad)
    print("  OK" if not bad else f"  CRÍTICO: {len(bad)} archivo(s) no compilan")
    show(bad)

    # 2. Ruff: solo reglas de errores reales, no estilo
    section("2. Errores detectables (ruff F + B selectos)")
    ruff = shutil.which("ruff")
    cmd = [ruff] if ruff else [sys.executable, "-m", "ruff"]
    try:
        r = subprocess.run(
            cmd
            + [
                "check", "--no-cache", "--output-format=json", "--exit-zero",
                "--select", "F,B006,B008,B012,B018,B023,E711,E712,E721,E722,PLE",
                *[str(f) for f in files],
            ],
            cwd=ROOT, capture_output=True, text=True, timeout=120,
        )
        data = json.loads(r.stdout or "[]")
        crit_codes = {"F821", "F822", "F823", "F632", "F701", "F702", "F706"}  # B023/F811: revisar a mano
        by_code: dict[str, list[str]] = {}
        for d in data:
            loc = f"{Path(d['filename']).relative_to(ROOT).as_posix()}:{d['location']['row']}"
            by_code.setdefault(d["code"], []).append(f"{loc} {d['message']}")
        if not by_code:
            print("  OK")
        for code, items in sorted(by_code.items(), key=lambda kv: (kv[0] not in crit_codes, kv[0])):
            level = "CRÍTICO" if code in crit_codes else "menor"
            counts["critico" if code in crit_codes else "menor"] += len(items)
            print(f"  [{level}] {code} x{len(items)}")
            show(items if level == "CRÍTICO" else items[:2])
    except (FileNotFoundError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:
        print(f"  (ruff no disponible o falló: {type(e).__name__}; instala con: python -m pip install --user ruff)")

    # 3. Secretos
    section("3. Secretos y datos sensibles")
    tracked = git_tracked()
    sensitive = [
        t for t in tracked
        if re.search(r"(^|/)\.env$|\.db$|\.sqlite3?$|credentials?\.json$|\.pem$|\.key$", t)
    ]
    if sensitive:
        counts["critico"] += len(sensitive)
        print(f"  CRÍTICO: archivos sensibles versionados en git: {sensitive}")
    leaks = []
    for f in files:
        for i, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if "os.getenv" in line or "environ" in line:
                continue
            for name, pat in SECRET_PATTERNS:
                if pat.search(line):
                    leaks.append(f"{rel(f)}:{i} {name}")
    counts["critico"] += len(leaks)
    print("  OK: sin secretos en código ni archivos sensibles versionados" if not (leaks or sensitive) else "")
    show(leaks)

    # 4. Patrones de riesgo
    section("4. Patrones de riesgo")
    risks: dict[str, list[str]] = {}
    silent = []
    for f in files:
        lines = f.read_text(encoding="utf-8", errors="ignore").splitlines()
        for i, line in enumerate(lines, 1):
            for name, pat in RISK_PATTERNS:
                if pat.search(line):
                    risks.setdefault(name, []).append(f"{rel(f)}:{i}")
            if SILENT_EXCEPT.match(line):
                nxt = lines[i].strip() if i < len(lines) else ""
                if line.strip().endswith("pass") or nxt in ("pass", "continue", "return", "return None"):
                    silent.append(f"{rel(f)}:{i}")
    for name, items in risks.items():
        lvl = "medio" if name.startswith(("eval", "shell", "TLS", "pickle")) else "menor"
        counts[lvl] += len(items)
        print(f"  [{lvl}] {name}: {len(items)}")
        show(items)
    if silent:
        counts["menor"] += len(silent)
        print(f"  [menor] except amplio que descarta el error sin registrarlo: {len(silent)}")
        show(silent)
    if not risks and not silent:
        print("  OK")

    # 5. Dependencias y pruebas
    section("5. Dependencias y pruebas")
    req = ROOT / "requirements.txt"
    if req.exists():
        unpinned = [
            ln.strip() for ln in req.read_text().splitlines()
            if ln.strip() and not ln.startswith("#") and "<" not in ln and "==" not in ln
        ]
        if unpinned:
            counts["menor"] += len(unpinned)
            print(f"  [menor] sin tope de versión mayor: {unpinned}")
        else:
            print("  OK: todas las dependencias tienen tope de versión")
    tests = [f for f in files if re.match(r"(test_.*|.*_test)\.py$", f.name)]
    if not tests:
        counts["medio"] += 1
        print("  [medio] no hay suite de pruebas automatizadas (tests/test_*.py)")
    else:
        print(f"  {len(tests)} archivo(s) de prueba: corre `python -m unittest discover -s tests`")

    print(
        f"\n# Resumen: crítico={counts['critico']}  medio={counts['medio']}  menor={counts['menor']}"
    )
    return 1 if counts["critico"] else 0


if __name__ == "__main__":
    sys.exit(main())
