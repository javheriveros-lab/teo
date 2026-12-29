"""Matriz de videos oficiales de I'AM (YouTube @iam-yosoy5878 y TikTok @iam_salud) y búsqueda por
combo, producto o tema, para que TEO comparta el video exacto que le corresponde a cada caso
en vez de inventar enlaces. Se edita a mano cuando se publican videos nuevos."""

import re

from product_images import _normalize

# Cada entrada: url, plataforma, titulo y temas (productos, combos o temas generales de hábitos). La búsqueda compara
# contra estos temas, no contra el título.
#
# Curaduría de cumplimiento (suplementos alimenticios): quedan fuera, a propósito, los testimonios y los videos que ligan
# un producto con una enfermedad, un síntoma, un órgano o un efecto. Los educativos no se asocian a ningún producto.
VIDEO_LIBRARY = [
    # --- YouTube: producto y educación ---
    {
        "url": "https://youtu.be/NoH0QjIlBds",
        "plataforma": "YouTube",
        "titulo": "Combo Biological Code: qué incluye",
        "temas": ["Combo Biological Code"],
    },
    {
        "url": "https://youtu.be/8cP6-GbFelY",
        "plataforma": "YouTube",
        "titulo": "Bisxantone: qué es este antioxidante",
        "temas": ["Bisxantone"],
    },
    {
        "url": "https://youtube.com/shorts/kI9Sa6EBIwM",
        "plataforma": "YouTube",
        "titulo": "Fiber Tabs en 7 segundos",
        "temas": ["Fiber Tabs"],
    },
    {
        "url": "https://youtu.be/Lc4dnGAaPQg",
        "plataforma": "YouTube",
        "titulo": "Por qué cuidar tu colon (plática del Dr. Joel Robbins)",
        "temas": ["colon", "digestión"],
    },
    {
        "url": "https://youtu.be/_dSPJSA_auk",
        "plataforma": "YouTube",
        "titulo": "Cómo funcionan los fitonutrientes en tus células",
        "temas": ["fitonutrientes", "nutrición celular", "optimización biológica", "cómo funcionan los suplementos"],
    },
    # --- TikTok @iam_salud ---
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7641775726332628244",
        "plataforma": "TikTok",
        "titulo": "Energía mental sin depender del café",
        "temas": ["café", "concentración"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7439194735694187831",
        "plataforma": "TikTok",
        "titulo": "Skincare para principiantes",
        "temas": ["piel", "skincare", "cuidado de la piel"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7653310418181442837",
        "plataforma": "TikTok",
        "titulo": "El café no te da energía real",
        "temas": ["café"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7652159216756460820",
        "plataforma": "TikTok",
        "titulo": "La optimización biológica no es de pocos",
        "temas": ["optimización biológica", "biohacking"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7647677502164356369",
        "plataforma": "TikTok",
        "titulo": "3 estafas comunes en suplementos",
        "temas": ["estafas", "desconfianza", "cómo elegir suplementos", "suplementos confiables"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7646883837372386581",
        "plataforma": "TikTok",
        "titulo": "La ansiedad por el dulce no es falta de voluntad",
        "temas": ["antojos", "azúcar"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7646612445875768597",
        "plataforma": "TikTok",
        "titulo": "El antioxidante más poderoso está en ti",
        "temas": ["antioxidantes"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7645124048120220946",
        "plataforma": "TikTok",
        "titulo": "El estrés crónico sabotea tus metas",
        "temas": ["estrés"],
    },
    {
        "url": "https://www.tiktok.com/@iam_salud/video/7592006858668346645",
        "plataforma": "TikTok",
        "titulo": "Cuida tu microbiota intestinal",
        "temas": ["microbiota", "digestión"],
    },
]

_ALLOWED_URL = re.compile(r"https://(www\.|m\.)?(youtube\.com|youtu\.be|tiktok\.com)/\S+")

for _video in VIDEO_LIBRARY:
    if not _ALLOWED_URL.fullmatch(_video["url"]):
        raise ValueError(f"URL de video no permitida en VIDEO_LIBRARY: {_video['url']}")
    if not _video.get("temas"):
        raise ValueError(f"El video {_video['url']} no tiene temas; no se podría recomendar.")

_EXACT_SCORE = 3
_PARTIAL_SCORE = 1


def find_videos(*terminos: str, limit: int = 2) -> list:
    """Videos más relevantes para los términos dados, en orden de prioridad: el primer término
    (normalmente el combo) pesa más que los siguientes (productos, tema). Coincidencia
    exacta con un tema vale más que una parcial (ej. "bisxantone" dentro de "Bisxantone PET")."""
    queries = [_normalize(t) for t in terminos if t and _normalize(t)]
    if not queries:
        return []

    scored = []
    for index, video in enumerate(VIDEO_LIBRARY):
        temas = [_normalize(t) for t in video["temas"]]
        score = 0
        for position, query in enumerate(queries):
            weight = len(queries) - position
            if query in temas:
                score += _EXACT_SCORE * weight
            elif any(query in tema or tema in query for tema in temas):
                score += _PARTIAL_SCORE * weight
        if score:
            # Desempate: primero el más específico
            # (menos temas), luego el que aparece primero.
            scored.append((score, -len(temas), -index, video))

    scored.sort(key=lambda item: item[:3], reverse=True)
    return [video for *_, video in scored[:limit]]
