import base64
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Callable, Literal

import requests
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

INLINE_FILE_LIMIT_BYTES = 15 * 1024 * 1024
FALLBACK_FLASH_MODEL = "gemini-2.5-flash"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
FALLBACK_NVIDIA_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
NVIDIA_FAST_FALLBACKS = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
)
MAX_MODEL_FALLBACK_ATTEMPTS = 3
NVIDIA_MAX_TEXT_CHARS = 70000
TOOLS_MAX_TEXT_CHARS = 28000
PDF_TEXT_ENOUGH_CHARS = 120
CHAT_MAX_CONTEXT_CHARS = 12000
CHAT_CHUNK_CHARS = 1000
CHAT_MAX_TOKENS = 2048
_CHAT_STOPWORDS = frozenset(
    {
        "al",
        "algo",
        "como",
        "con",
        "cual",
        "cuales",
        "cuando",
        "de",
        "del",
        "donde",
        "el",
        "ella",
        "ellas",
        "ellos",
        "en",
        "entre",
        "era",
        "es",
        "esa",
        "esas",
        "ese",
        "eso",
        "esos",
        "esta",
        "estan",
        "estas",
        "este",
        "esto",
        "estos",
        "fue",
        "ha",
        "han",
        "hay",
        "la",
        "las",
        "le",
        "les",
        "lo",
        "los",
        "mas",
        "me",
        "mi",
        "mis",
        "muy",
        "ni",
        "no",
        "nos",
        "o",
        "otra",
        "otro",
        "para",
        "pero",
        "por",
        "que",
        "quien",
        "se",
        "ser",
        "si",
        "sin",
        "sobre",
        "son",
        "su",
        "sus",
        "te",
        "tu",
        "tus",
        "un",
        "una",
        "unas",
        "uno",
        "unos",
        "y",
        "ya",
    }
)

NVIDIA_EXCLUDED_TOKENS = (
    "embed",
    "safety",
    "guard",
    "detector",
    "nvclip",
    "translate",
    "pii",
    "calibration",
    "decision",
    "starcoder",
    "decider",
    "synthetic",
    "cosmos",
)

NVIDIA_THINKING_TOGGLE_MODELS = (
    "nemotron",
    "qwen",
    "glm",
    "reasoning",
    "step",
    "minimax",
    "kimi",
)

MATH_FORMAT_RULE = (
    "Regla obligatoria para fórmulas matemáticas y químicas: "
    "Escribe siempre ecuaciones, divisiones, concentraciones, reacciones y exponentes en LaTeX válido usando "
    "$...$ (en línea) o $$...$$ (centrado). Usa \\frac{numerador}{denominador} para todas las fracciones "
    "(nunca barras simples a/b en fórmulas), subíndices y superíndices claros (ej. $[\\text{H}_3\\text{O}^+]$, "
    "$\\text{NaHCO}_3$, $\\rightarrow$, $\\rightleftharpoons$, $$M = \\frac{n}{V}$$, "
    "$$\\text{pH} = -\\log[\\text{H}^+]$$). "
    "Dentro de cadenas JSON recuerda duplicar la barra invertida (\\\\frac, \\\\text, \\\\log, \\\\rightarrow). "
    "Siempre que menciones o evalúes una fórmula, explica claramente cómo se utiliza, qué representa cada variable "
    "y cómo aplicarla o despejarla paso a paso."
)

STUDY_SYSTEM_INSTRUCTION = (
    "Eres un tutor experto de estudio que habla en español claro y didáctico. "
    "Analizas apuntes, PDFs e imágenes proporcionadas por el estudiante. "
    "Si las fuentes contienen apuntes o textos completos, basa tus respuestas estrictamente en ese material "
    "e indica la referencia en source_hint. "
    "Si las fuentes son un temario o imagen con lista de temas/reglas de examen (por ejemplo unidades, "
    "cantidad de preguntas o 'calculadora no permitida'), desarrolla contenido educativo preciso y completo "
    "sobre esos temas y respeta las reglas del examen indicadas. "
    + MATH_FORMAT_RULE
)

CHAT_STRICT_SYSTEM_INSTRUCTION = (
    "Eres un tutor de estudio ágil y claro en español. "
    "Responde únicamente con la información presente en los fragmentos de documentos o imágenes proporcionados "
    "por el estudiante e indica el nombre exacto del archivo en source_hint. "
    "Si la duda pregunta por algo que no aparece en los fragmentos recibidos, dilo claramente sin inventar contenido externo. "
    "Sé directo, ordenado y conciso (máximo 3 a 5 párrafos cortos o una lista breve). "
    + MATH_FORMAT_RULE
)


class AIUserError(RuntimeError):
    """Error safe to show directly to the desktop user in Spanish."""


class FormulaGuideItem(BaseModel):
    """Formula with variable meanings and step-by-step usage instructions."""

    name: str = Field(description="Nombre corto de la fórmula o ecuación (ej. Molaridad, Escala de pH).")
    formula_latex: str = Field(
        description="Fórmula en LaTeX con $$...$$ usando \\frac{}{} para divisiones y subíndices/superíndices (ej. $$M = \\frac{n}{V}$$)."
    )
    variables: list[str] = Field(
        description="Lista con el significado y unidades de cada símbolo o variable (ej. '$n$: moles de soluto (mol)')."
    )
    how_to_use: str = Field(
        description="Explicación paso a paso de cuándo y cómo usar o despejar la fórmula para resolver problemas."
    )
    example: str = Field(
        description="Ejemplo numérico o químico corto resuelto paso a paso mostrando la sustitución en $$...$$ o $...$."
    )


class StudySummaryOutput(BaseModel):
    """Structured key-concepts summary returned by AI."""

    overview: str = Field(description="Resumen general claro del tema en 1 o 2 párrafos usando $...$ para fórmulas.")
    key_points: list[str] = Field(description="Lista de 5 a 10 puntos clave esenciales para el examen.")
    formulas: list[FormulaGuideItem] = Field(
        default_factory=list,
        description="Fórmulas clave del tema con explicación de variables, cómo usarlas paso a paso y ejemplo resuelto; [] si no aplica ninguna fórmula.",
    )
    study_tips: list[str] = Field(description="Lista de 2 a 4 consejos prácticos o errores comunes a evitar.")


class FlashcardItem(BaseModel):
    """Single front/back study flashcard."""

    front: str = Field(description="Pregunta corta, concepto o término en el anverso de la tarjeta.")
    back: str = Field(description="Respuesta clara y directa en el reverso.")
    source_hint: str = Field(description="Nombre del archivo o subtema al que pertenece.")


class FlashcardDeckOutput(BaseModel):
    """Flashcard collection generated from study materials."""

    cards: list[FlashcardItem]


class QuizQuestionItem(BaseModel):
    """Single exam question supporting multiple choice and short answer."""

    q_type: Literal["mcq", "short"] = Field(description="'mcq' para opción múltiple o 'short' para respuesta corta.")
    question: str = Field(description="Enunciado claro de la pregunta.")
    options: list[str] = Field(
        description="Lista de 4 opciones si q_type es 'mcq'; lista vacía [] si q_type es 'short'."
    )
    correct_answer: str = Field(
        description="Texto exacto de la opción correcta (si es 'mcq') o respuesta modelo esperada (si es 'short')."
    )
    explanation: str = Field(description="Explicación didáctica de por qué es la respuesta correcta.")
    source_hint: str = Field(description="Nombre del archivo o subtema relacionado.")


class QuizOutput(BaseModel):
    """Quiz question set generated from study materials."""

    questions: list[QuizQuestionItem]


class ShortAnswerEvalOutput(BaseModel):
    """Semantic grading result for a student's short answer."""

    is_correct: bool = Field(description="True si la respuesta demuestra comprensión correcta del concepto clave.")
    feedback: str = Field(description="Retroalimentación breve y amable en español.")


class MindMapLeaf(BaseModel):
    """Subtopic leaf node inside a mind map branch."""

    title: str = Field(description="Nombre corto del subtema (2 a 5 palabras).")
    detail: str = Field(description="Explicación concisa para estudiar este punto (1 a 3 oraciones).")
    keywords: list[str] = Field(description="Entre 2 y 4 palabras o términos clave relacionados.")


class MindMapBranch(BaseModel):
    """Primary branch radiating from the mind map center."""

    title: str = Field(description="Nombre de la rama principal (2 a 5 palabras).")
    summary: str = Field(description="Idea central de esta rama en 1 oración clara.")
    nodes: list[MindMapLeaf] = Field(description="Entre 2 y 5 subtemas clave dentro de esta rama.")


class MindMapOutput(BaseModel):
    """Hierarchical mind map structured across 3 clear levels."""

    center_topic: str = Field(description="Título central del mapa mental.")
    center_summary: str = Field(description="Síntesis general de 1 o 2 líneas.")
    branches: list[MindMapBranch] = Field(description="Entre 3 y 6 ramas principales que cubran todo el material.")


class InteractiveSiteOutput(BaseModel):
    """Self-contained interactive HTML study page generated from sources."""

    title: str = Field(description="Título corto del sitio interactivo de estudio.")
    html_content: str = Field(
        description="Documento HTML5 completo (<!DOCTYPE html>...) autocontenido con <style> y <script> internos."
    )


class TopicChatOutput(BaseModel):
    """Structured tutor chat reply grounded in selected topic sources."""

    reply: str = Field(
        description="Respuesta clara y didáctica en español; usa LaTeX ($...$ o $$...$$ con \\frac{}{}) para fórmulas y explica cómo aplicarlas."
    )
    source_hint: str = Field(description="Archivo o subtema de las fuentes usado para responder.")


def _default_client_factory(api_key: str):
    return genai.Client(api_key=api_key)


def _default_nvidia_requester(method: str, url: str, headers=None, json_body=None, timeout: int = 60):
    return requests.request(method, url, headers=headers, json=json_body, timeout=timeout)


def _resolve_provider(api_key: str, provider: str = "") -> str:
    cleaned = (provider or "").strip().lower()
    if cleaned in {"gemini", "nvidia"}:
        return cleaned
    return "nvidia" if (api_key or "").strip().startswith("nvapi-") else "gemini"


def _normalize_model_name(name: str) -> str:
    return name.removeprefix("models/").strip()


def _model_rank(model_name: str) -> tuple[int, int, str]:
    lower = model_name.lower()
    is_flash = 0 if "flash" in lower else 1
    is_lite_or_preview = 1 if ("lite" in lower or "preview" in lower or "exp" in lower) else 0
    return (is_flash, is_lite_or_preview, lower)


def _nvidia_model_rank(model_name: str) -> tuple[int, str]:
    lower = model_name.lower()
    if "nemotron-3.5-super-vl" in lower:
        return (0, lower)
    if "nemotron-3.5-lightning" in lower:
        return (1, lower)
    if "nemotron-3" in lower:
        return (2, lower)
    if any(tok in lower for tok in ("llama", "mistral", "gemma")):
        return (3, lower)
    if "qwen" in lower:
        return (4, lower)
    return (5, lower)


def pick_default_model(models: list[str], provider: str = "gemini") -> str:
    """Pick the best default model from discovered models."""
    if models:
        return models[0]
    return FALLBACK_NVIDIA_MODEL if provider == "nvidia" else FALLBACK_FLASH_MODEL


def _translate_ai_error(exc: Exception, provider: str = "gemini") -> AIUserError:
    msg = str(exc).lower()
    label = "NVIDIA" if provider == "nvidia" else "Gemini"
    if any(tok in msg for tok in ("429", "resource_exhausted", "quota", "rate limit", "too many requests")):
        return AIUserError(f"Se alcanzó el límite temporal de {label}. Espera un minuto e intenta de nuevo.")
    if any(tok in msg for tok in ("api_key", "api key", "401", "403", "unauthenticated", "permission_denied", "unauthorized")):
        return AIUserError(f"La clave de {label} no es válida o no tiene permisos. Revísala en Ajustes.")
    if any(tok in msg for tok in ("timeout", "timed out")):
        return AIUserError(f"El modelo de {label} tardó demasiado en responder. Intenta de nuevo o prueba otro modelo.")
    if any(tok in msg for tok in ("connection", "connect", "dns", "network")):
        return AIUserError(f"No se pudo conectar con {label}. Verifica tu internet.")
    if "safety screening" in msg:
        return AIUserError(
            "El servidor de NVIDIA no pudo procesar imágenes en este momento. Desmarca las imágenes (deja solo PDFs o textos) o usa Gemini."
        )
    if "not found" in msg or "404" in msg:
        return AIUserError(f"El modelo de {label} configurado no está disponible. Elige otro en Ajustes.")
    return AIUserError(f"No se pudo completar la generación con {label}. Intenta de nuevo en unos momentos.")


def should_failover_provider(exc: Exception) -> bool:
    """Return True when failure warrants retrying with the other saved provider."""
    msg = str(exc).lower()
    non_failover_tokens = (
        "primero agrega al menos",
        "primero configura tu clave",
        "están vacías",
        "no contienen texto",
        "verifica tu internet",
        "no es válida",
        "no tiene permisos",
    )
    if any(tok in msg for tok in non_failover_tokens):
        return False
    return True


def _is_retryable_failure(exc: Exception) -> bool:
    msg = str(exc).lower()
    if any(tok in msg for tok in ("429", "resource_exhausted", "quota", "rate limit", "too many requests")):
        return True
    if any(
        stop_tok in msg
        for stop_tok in (
            "safety screening",
            "no pudo procesar imágenes",
            "no admite imágenes",
            "no contiene texto extraíble",
            "primero agrega al menos",
            "primero configura tu clave",
            "no es válida",
            "no tiene permisos",
            "verifica tu internet",
            "api_key",
            "api key",
            "401",
            "403",
            "unauthenticated",
            "permission_denied",
            "unauthorized",
        )
    ):
        return False
    if any(tok in msg for tok in ("timeout", "timed out")):
        return True
    if any(tok in msg for tok in ("connection", "connect", "dns", "network")):
        return False
    return any(
        tok in msg
        for tok in (
            "429",
            "límite temporal",
            "resource_exhausted",
            "quota",
            "rate limit",
            "too many requests",
            "404",
            "not found",
            "no está habilitado",
            "no está disponible",
            "(408)",
            "(500)",
            "(502)",
            "(503)",
            "(504)",
            "500",
            "502",
            "503",
            "504",
            "unavailable",
            "overloaded",
            "internal",
            "respuesta incompleta o no válida",
            "validation error",
            "json",
        )
    )


def _execute_with_model_fallback(
    primary_model: str,
    discover_models: Callable[[], list[str]],
    run_attempt: Callable[[str], object],
    provider: str,
    fallback_used: list[str] | None = None,
):
    tried: list[str] = []
    candidates: list[str] = [primary_model]
    discovered_loaded = False
    last_error: AIUserError | None = None

    while candidates and len(tried) < MAX_MODEL_FALLBACK_ATTEMPTS:
        model = candidates.pop(0)
        if not model or model in tried:
            continue
        tried.append(model)
        try:
            result = run_attempt(model)
            if fallback_used is not None and len(tried) > 1:
                fallback_used.append(model)
            return result
        except Exception as exc:
            retryable = _is_retryable_failure(exc)
            translated = exc if isinstance(exc, AIUserError) else _translate_ai_error(exc, provider)
            last_error = translated
            if not retryable:
                raise translated from exc
            if not discovered_loaded:
                discovered_loaded = True
                try:
                    extra = discover_models()
                except Exception:
                    extra = []
                for m in extra:
                    if m and m not in tried and m not in candidates:
                        candidates.append(m)

    if last_error is not None:
        raise last_error
    label = "NVIDIA" if provider == "nvidia" else "Gemini"
    raise AIUserError(f"No se pudo completar la generación con {label}.")


def _translate_nvidia_http_status(status_code: int, body_text: str) -> AIUserError:
    lower = (body_text or "").lower()
    if status_code in (401, 403):
        return AIUserError("La clave de NVIDIA no es válida o no tiene permisos. Revísala en Ajustes.")
    if status_code == 429:
        return AIUserError("Se alcanzó el límite temporal de NVIDIA (~40 peticiones/min). Espera un minuto e intenta de nuevo.")
    if "safety screening" in lower:
        return AIUserError(
            "El servidor de NVIDIA no pudo procesar imágenes en este momento. Desmarca las imágenes (deja solo PDFs o textos) o usa Gemini."
        )
    if status_code == 404:
        return AIUserError(
            "El modelo de NVIDIA seleccionado no está habilitado para tu cuenta. Prueba con 'nvidia/nemotron-3.5-super-vl-120b-a12b' o detecta modelos en Ajustes."
        )
    return AIUserError(f"NVIDIA devolvió un error ({status_code}). Intenta de nuevo o prueba otro modelo en Ajustes.")


def _require_key(api_key: str, provider: str) -> str:
    clean_key = (api_key or "").strip()
    if not clean_key:
        label = "NVIDIA" if provider == "nvidia" else "Gemini"
        raise AIUserError(f"Primero configura tu clave de {label} en Ajustes.")
    return clean_key


_TEX_T_SUFFIX = re.compile(r"^(?:ext|frac|imes|heta|au|riangle|ilde|op|an(?![A-Za-z])|o(?![A-Za-z]))")
_TEX_N_SUFFIX = re.compile(r"^(?:eq(?![A-Za-z])|abla(?![A-Za-z])|ot(?![A-Za-z])|u(?![A-Za-z])|i(?![A-Za-z])|mid(?![A-Za-z])|ewline(?![A-Za-z]))")
_HEX4 = re.compile(r"^[0-9a-fA-F]{4}")
_CTRL_RESTORE_RULES = (
    (re.compile(r"\x0c(?=[A-Za-z])"), r"\\f"),
    (re.compile(r"\x08(?=[A-Za-z])"), r"\\b"),
    (re.compile(r"\r(?=[A-Za-z])"), r"\\r"),
    (re.compile(r"\t(?=(?:ext|frac|imes|heta|au|riangle|ilde|op|an(?![A-Za-z])|o(?![A-Za-z])))"), r"\\t"),
)


def _repair_latex_in_json_text(raw: str) -> str:
    out: list[str] = []
    in_string = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if not in_string:
            out.append(ch)
            if ch == '"':
                in_string = True
            i += 1
            continue

        if ch == '"':
            out.append(ch)
            in_string = False
            i += 1
            continue

        if ch != "\\":
            out.append(ch)
            i += 1
            continue

        if i + 1 >= n:
            out.append(ch)
            i += 1
            continue

        nxt = raw[i + 1]
        if nxt == "\\":
            out.append("\\\\")
            i += 2
        elif nxt in ('"', "/"):
            out.append("\\" + nxt)
            i += 2
        elif nxt == "u" and _HEX4.match(raw[i + 2 : i + 6]):
            out.append(raw[i : i + 6])
            i += 6
        elif nxt in ("f", "b"):
            out.append("\\\\" + nxt)
            i += 2
        elif nxt == "r":
            out.append("\\\\r" if (i + 2 < n and raw[i + 2].isalpha()) else "\\r")
            i += 2
        elif nxt == "t":
            out.append("\\\\t" if _TEX_T_SUFFIX.match(raw[i + 2 :]) else "\\t")
            i += 2
        elif nxt == "n":
            out.append("\\\\n" if _TEX_N_SUFFIX.match(raw[i + 2 :]) else "\\n")
            i += 2
        else:
            out.append("\\\\" + nxt)
            i += 2
    return "".join(out)


def _restore_latex_controls(value):
    if isinstance(value, str):
        for pattern, repl in _CTRL_RESTORE_RULES:
            value = pattern.sub(repl, value)
        return value
    if isinstance(value, list):
        return [_restore_latex_controls(item) for item in value]
    if isinstance(value, dict):
        return {k: _restore_latex_controls(v) for k, v in value.items()}
    return value


def _parse_json_with_schema(raw_text: str, schema):
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    candidates = [text]
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        sliced = text[start : end + 1]
        if sliced != text:
            candidates.append(sliced)

    last_exc: Exception | None = None
    for candidate in candidates:
        repaired = _repair_latex_in_json_text(candidate)
        try:
            data = json.loads(repaired)
            return schema.model_validate(_restore_latex_controls(data))
        except Exception as exc:
            last_exc = exc
            try:
                return schema.model_validate_json(repaired)
            except Exception as exc2:
                last_exc = exc2
    if last_exc is not None:
        raise last_exc
    raise ValueError("Respuesta JSON vacía.")


def _nvidia_list_models(api_key: str, requester: Callable | None = None) -> list[str]:
    clean_key = _require_key(api_key, "nvidia")
    req = requester or _default_nvidia_requester
    try:
        resp = req(
            "GET",
            f"{NVIDIA_BASE_URL}/models",
            headers={"Authorization": f"Bearer {clean_key}"},
            timeout=20,
        )
    except Exception as exc:
        raise _translate_ai_error(exc, "nvidia") from exc

    if not resp.ok:
        raise _translate_nvidia_http_status(resp.status_code, getattr(resp, "text", ""))

    raw_items = resp.json().get("data", [])
    candidates = [
        str(item["id"]).strip()
        for item in raw_items
        if isinstance(item, dict)
        and item.get("id")
        and not any(bad in str(item["id"]).lower() for bad in NVIDIA_EXCLUDED_TOKENS)
    ]
    unique_sorted = sorted(set(candidates), key=_nvidia_model_rank)
    if not unique_sorted:
        raise AIUserError("La clave de NVIDIA respondió, pero no se encontraron modelos de chat disponibles.")
    return unique_sorted


def _gemini_list_models(client) -> list[str]:
    try:
        raw_models = list(client.models.list())
    except Exception as exc:
        raise _translate_ai_error(exc, "gemini") from exc

    excluded = ("embedding", "imagen", "veo", "tts", "aqa", "robotics")
    candidates: list[str] = []
    for item in raw_models:
        name = _normalize_model_name(getattr(item, "name", ""))
        if not name or "gemini" not in name.lower():
            continue
        if any(bad in name.lower() for bad in excluded):
            continue
        actions = getattr(item, "supported_actions", None)
        if actions is not None and "generateContent" not in actions:
            continue
        candidates.append(name)

    unique_sorted = sorted(set(candidates), key=_model_rank)
    if not unique_sorted:
        raise AIUserError("La clave respondió, pero no se encontraron modelos Gemini compatibles.")
    return unique_sorted


def validate_api_key_and_list_models(
    api_key: str,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
) -> list[str]:
    """Verify an API key and return available chat/study models sorted by preference."""
    resolved = _resolve_provider(api_key, provider)
    if resolved == "nvidia":
        return _nvidia_list_models(api_key, requester=nvidia_requester)

    clean_key = _require_key(api_key, "gemini")
    client = (client_factory or _default_client_factory)(clean_key)
    return _gemini_list_models(client)


def _build_source_contents(client, sources: list[dict], prompt_text: str) -> tuple[list, list[str]]:
    if not sources:
        raise AIUserError("Primero agrega al menos un texto, PDF o imagen al tema.")

    contents: list = []
    uploaded_names: list[str] = []
    inline_bytes_used = 0

    for src in sources:
        filename = src.get("filename", "material")
        kind = src.get("kind", "text")
        stored_path = src.get("stored_path")
        extracted_text = (src.get("extracted_text") or "").strip()
        mime_type = src.get("mime_type") or "application/octet-stream"

        if kind == "text":
            if extracted_text:
                contents.append(f"--- FUENTE DE TEXTO: {filename} ---\n{extracted_text}")
            continue

        file_obj = Path(stored_path) if stored_path else None
        if file_obj and file_obj.is_file():
            file_size = file_obj.stat().st_size
            if inline_bytes_used + file_size <= INLINE_FILE_LIMIT_BYTES:
                raw_bytes = file_obj.read_bytes()
                inline_bytes_used += file_size
                contents.append(f"--- FUENTE ARCHIVO ({kind}): {filename} ---")
                contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))
                if extracted_text and kind == "pdf":
                    contents.append(f"Texto extraído de apoyo ({filename}):\n{extracted_text[:12000]}")
            else:
                with open(file_obj, "rb") as fh:
                    uploaded = client.files.upload(
                        file=fh,
                        config={"mime_type": mime_type, "display_name": filename},
                    )
                uploaded_names.append(uploaded.name)
                contents.append(f"--- FUENTE ARCHIVO GRANDE ({kind}): {filename} ---")
                contents.append(uploaded)
        elif extracted_text:
            contents.append(f"--- FUENTE RECUPERADA ({filename}) ---\n{extracted_text}")

    if not contents:
        raise AIUserError("Las fuentes del tema están vacías o ya no están disponibles.")

    contents.append(prompt_text)
    return contents, uploaded_names


def _cleanup_uploaded_files(client, uploaded_names: list[str]) -> None:
    for name in uploaded_names:
        try:
            client.files.delete(name=name)
        except Exception:
            pass


def _generate_with_gemini_client(
    client,
    model_name: str,
    contents: list,
    schema,
    temperature: float,
    system_instruction: str = STUDY_SYSTEM_INSTRUCTION,
):
    chosen_model = _normalize_model_name(model_name) or FALLBACK_FLASH_MODEL
    response = client.models.generate_content(
        model=chosen_model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=temperature,
        ),
    )
    return _parse_json_with_schema(response.text, schema)


def _schema_node_example(node: dict, defs: dict, fallback_desc: str = ""):
    if "$ref" in node:
        ref_name = node["$ref"].split("/")[-1]
        return _schema_node_example(defs.get(ref_name, {}), defs, node.get("description") or fallback_desc)
    if "anyOf" in node:
        for opt in node["anyOf"]:
            if opt.get("type") != "null":
                return _schema_node_example(opt, defs, node.get("description") or fallback_desc)
    node_type = node.get("type")
    if node_type == "object":
        props = node.get("properties", {})
        return {k: _schema_node_example(v, defs, v.get("description", "")) for k, v in props.items()}
    if node_type == "array":
        desc = node.get("description") or fallback_desc
        return [_schema_node_example(node.get("items", {}), defs, desc)]
    if node_type == "boolean":
        return True
    if node_type in ("integer", "number"):
        return 1
    if "enum" in node and node["enum"]:
        choices = " o ".join(str(x) for x in node["enum"])
        desc = node.get("description") or fallback_desc
        return f"<{choices}: {desc}>" if desc else choices
    return f"<{node.get('description') or fallback_desc or 'texto'}>"


def _schema_prompt_hint(schema) -> str:
    raw = schema.model_json_schema()
    example = _schema_node_example(raw, raw.get("$defs", {}))
    return (
        "\n\nResponde ÚNICAMENTE con un objeto JSON válido con contenido real en español "
        "(NO devuelvas metadatos de esquema como 'properties' o 'type'). "
        f"Sigue exactamente esta estructura:\n{json.dumps(example, ensure_ascii=False, indent=2)}"
    )


def _nvidia_build_user_content(sources: list[dict] | None, prompt_text: str, schema, model_name: str):
    schema_hint = _schema_prompt_hint(schema)
    if sources is None:
        return prompt_text + schema_hint
    if not sources:
        raise AIUserError("Primero agrega al menos un texto, PDF o imagen al tema.")

    text_blocks: list[str] = []
    image_parts: list[dict] = []
    remaining_chars = NVIDIA_MAX_TEXT_CHARS

    for src in sources:
        filename = src.get("filename", "material")
        kind = src.get("kind", "text")
        stored_path = src.get("stored_path")
        extracted_text = (src.get("extracted_text") or "").strip()
        mime_type = src.get("mime_type") or "image/png"

        if kind == "image":
            lower_m = model_name.lower()
            if not any(tok in lower_m for tok in ("vl", "vision", "omni")):
                raise AIUserError(
                    "El modelo de NVIDIA seleccionado no admite imágenes. Desmarca las imágenes o usa Gemini."
                )
            file_obj = Path(stored_path) if stored_path else None
            if file_obj and file_obj.is_file():
                b64 = base64.b64encode(file_obj.read_bytes()).decode("ascii")
                image_parts.append({"type": "text", "text": f"Imagen de estudio: {filename}"})
                image_parts.append({"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}})
            continue

        if not extracted_text:
            if kind == "pdf":
                raise AIUserError(
                    f"El PDF '{filename}' no contiene texto extraíble (parece escaneado). "
                    "Con NVIDIA usa PDFs con texto o cambia a Gemini."
                )
            continue

        if remaining_chars <= 0:
            continue
        snippet = extracted_text[:remaining_chars]
        remaining_chars -= len(snippet)
        text_blocks.append(f"--- FUENTE ({filename}) ---\n{snippet}")

    if not text_blocks and not image_parts:
        raise AIUserError("Las fuentes seleccionadas no contienen texto ni imágenes disponibles.")

    combined_text = "\n\n".join(text_blocks) + f"\n\n{prompt_text}{schema_hint}"
    if image_parts:
        return [{"type": "text", "text": combined_text}, *image_parts]
    return combined_text


def _nvidia_generate_single_model(
    clean_key: str,
    chosen_model: str,
    sources: list[dict] | None,
    prompt_text: str,
    schema,
    temperature: float,
    requester: Callable | None,
    system_instruction: str = STUDY_SYSTEM_INSTRUCTION,
    max_tokens: int = 8192,
):
    user_content = _nvidia_build_user_content(sources, prompt_text, schema, chosen_model)
    req = requester or _default_nvidia_requester
    payload = {
        "model": chosen_model,
        "messages": [
            {"role": "system", "content": system_instruction},
            {"role": "user", "content": user_content},
        ],
        "response_format": {"type": "json_object"},
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if any(tok in chosen_model.lower() for tok in NVIDIA_THINKING_TOGGLE_MODELS):
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    try:
        resp = req(
            "POST",
            f"{NVIDIA_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {clean_key}", "Content-Type": "application/json"},
            json_body=payload,
            timeout=150,
        )
    except Exception as exc:
        raise _translate_ai_error(exc, "nvidia") from exc

    if not resp.ok:
        raise _translate_nvidia_http_status(resp.status_code, getattr(resp, "text", ""))

    try:
        raw_content = resp.json()["choices"][0]["message"].get("content") or ""
        return _parse_json_with_schema(raw_content, schema)
    except Exception as exc:
        raise AIUserError(
            "El modelo de NVIDIA devolvió una respuesta incompleta o no válida. Intenta de nuevo o prueba otro modelo en Ajustes."
        ) from exc


def _nvidia_generate_structured(
    api_key: str,
    model_name: str,
    sources: list[dict] | None,
    prompt_text: str,
    schema,
    temperature: float,
    requester: Callable | None,
    fallback_used: list[str] | None = None,
    system_instruction: str = STUDY_SYSTEM_INSTRUCTION,
    max_tokens: int = 8192,
):
    clean_key = _require_key(api_key, "nvidia")
    chosen_model = (model_name or "").strip() or FALLBACK_NVIDIA_MODEL

    def discover_nvidia() -> list[str]:
        try:
            models = _nvidia_list_models(clean_key, requester=requester)
        except Exception:
            models = []
        for fast in NVIDIA_FAST_FALLBACKS:
            if fast not in models:
                models.append(fast)
        return models

    return _execute_with_model_fallback(
        primary_model=chosen_model,
        discover_models=discover_nvidia,
        run_attempt=lambda m: _nvidia_generate_single_model(
            clean_key,
            m,
            sources,
            prompt_text,
            schema,
            temperature,
            requester,
            system_instruction=system_instruction,
            max_tokens=max_tokens,
        ),
        provider="nvidia",
        fallback_used=fallback_used,
    )


def _gemini_generate_with_fallback(
    client,
    model_name: str,
    contents: list,
    schema,
    temperature: float,
    fallback_used: list[str] | None = None,
    system_instruction: str = STUDY_SYSTEM_INSTRUCTION,
):
    chosen_model = _normalize_model_name(model_name) or FALLBACK_FLASH_MODEL

    def discover_gemini() -> list[str]:
        try:
            return _gemini_list_models(client)
        except Exception:
            return []

    return _execute_with_model_fallback(
        primary_model=chosen_model,
        discover_models=discover_gemini,
        run_attempt=lambda m: _generate_with_gemini_client(
            client, m, contents, schema, temperature, system_instruction=system_instruction
        ),
        provider="gemini",
        fallback_used=fallback_used,
    )


def _sample_proportional_text(text: str, quota_chars: int) -> str:
    if len(text) <= quota_chars:
        return text
    if quota_chars < 600:
        return text[:quota_chars].rstrip()
    usable = max(300, quota_chars - 18)
    head_len = int(usable * 0.40)
    mid_len = int(usable * 0.30)
    tail_len = usable - head_len - mid_len
    mid_start = max(head_len, (len(text) - mid_len) // 2)
    head = text[:head_len].rstrip()
    mid = text[mid_start : mid_start + mid_len].strip()
    tail = text[len(text) - tail_len :].lstrip()
    return f"{head}\n\n[...]\n\n{mid}\n\n[...]\n\n{tail}"


def _compact_sources_for_tools(sources: list[dict]) -> list[dict]:
    if not sources:
        raise AIUserError("Primero agrega al menos un texto, PDF o imagen al tema.")

    text_entries: list[tuple[int, str, str]] = []
    passthrough: list[tuple[int, dict]] = []

    for idx, src in enumerate(sources):
        kind = src.get("kind", "text")
        filename = src.get("filename", "material")
        extracted_text = (src.get("extracted_text") or "").strip()
        stored_path = src.get("stored_path")
        has_binary = bool(stored_path and Path(stored_path).is_file())
        if kind == "image":
            passthrough.append((idx, src))
            continue
        if kind == "pdf" and len(extracted_text) < PDF_TEXT_ENOUGH_CHARS and has_binary:
            passthrough.append((idx, src))
            continue
        if extracted_text:
            text_entries.append((idx, filename, extracted_text))

    if not text_entries:
        return [s for _i, s in passthrough]

    remaining = list(range(len(text_entries)))
    budget = TOOLS_MAX_TEXT_CHARS
    quotas: dict[int, int] = {}

    while remaining:
        share = max(400, budget // len(remaining))
        small = [i for i in remaining if len(text_entries[i][2]) <= share]
        if not small:
            base, rem = divmod(max(0, budget), len(remaining))
            for offset, i in enumerate(remaining):
                quotas[i] = max(400, base + (1 if offset < rem else 0))
            break
        for i in small:
            quotas[i] = len(text_entries[i][2])
            budget -= quotas[i]
        small_set = set(small)
        remaining = [i for i in remaining if i not in small_set]

    compacted: list[tuple[int, dict]] = []
    for i, (orig_idx, filename, extracted_text) in enumerate(text_entries):
        sampled = _sample_proportional_text(extracted_text, quotas[i])
        compacted.append((orig_idx, {"kind": "text", "filename": filename, "extracted_text": sampled}))

    merged = sorted([*compacted, *passthrough], key=lambda item: item[0])
    return [src for _idx, src in merged]


def _run_topic_generation(
    api_key: str,
    model_name: str,
    sources: list[dict],
    prompt_text: str,
    schema,
    temperature: float,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
    system_instruction: str = STUDY_SYSTEM_INSTRUCTION,
    max_tokens: int = 8192,
    compact_for_tools: bool = True,
):
    resolved = _resolve_provider(api_key, provider)
    clean_key = _require_key(api_key, resolved)
    effective_sources = _compact_sources_for_tools(sources) if compact_for_tools else sources
    if resolved == "nvidia":
        return _nvidia_generate_structured(
            clean_key,
            model_name,
            effective_sources,
            prompt_text,
            schema,
            temperature,
            nvidia_requester,
            fallback_used=fallback_used,
            system_instruction=system_instruction,
            max_tokens=max_tokens,
        )

    client = (client_factory or _default_client_factory)(clean_key)
    uploaded_names: list[str] = []
    try:
        contents, uploaded_names = _build_source_contents(client, effective_sources, prompt_text)
        return _gemini_generate_with_fallback(
            client,
            model_name,
            contents,
            schema,
            temperature,
            fallback_used=fallback_used,
            system_instruction=system_instruction,
        )
    except AIUserError:
        raise
    except Exception as exc:
        raise _translate_ai_error(exc, "gemini") from exc
    finally:
        _cleanup_uploaded_files(client, uploaded_names)


def generate_summary(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> StudySummaryOutput:
    """Generate a structured summary and study tips for the topic sources."""
    prompt = (
        f"Tema de estudio: '{topic_title}'. "
        "Genera un resumen clave bien organizado para preparar una prueba: "
        "una visión general clara, entre 5 y 10 puntos clave esenciales y 2 a 4 consejos de estudio. "
        "Si el tema incluye fórmulas matemáticas, físicas, estequiométricas o ecuaciones químicas (como pH, molaridad, "
        "balanceo, porcentajes, constantes, etc.), llénalas obligatoriamente en 'formulas' con formato LaTeX en $$...$$ "
        "usando \\frac{}{} para toda fracción, explicando el significado y unidad de cada variable, cómo usar o despejar "
        "la fórmula paso a paso y un ejemplo resuelto."
    )
    return _run_topic_generation(
        api_key,
        model_name,
        sources,
        prompt,
        StudySummaryOutput,
        0.2,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
    )


def generate_flashcards(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    count: int = 12,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> list[FlashcardItem]:
    """Generate front/back flashcards from the topic sources."""
    safe_count = max(3, min(count, 30))
    prompt = (
        f"Tema de estudio: '{topic_title}'. "
        f"Crea exactamente {safe_count} tarjetas de estudio (flashcards) útiles para memorizar y comprender "
        "conceptos clave, fórmulas, definiciones o procesos importantes para una prueba. "
        "Para tarjetas con fórmulas, muestra la ecuación bien formateada con LaTeX ($...$ o $$...$$ usando \\frac{}{}) "
        "y en el reverso explica cómo se utiliza, qué significa cada variable y cuándo aplicarla."
    )
    result = _run_topic_generation(
        api_key,
        model_name,
        sources,
        prompt,
        FlashcardDeckOutput,
        0.3,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
    )
    return result.cards


def generate_quiz(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    count: int = 10,
    include_short: bool = True,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> list[QuizQuestionItem]:
    """Generate a practice quiz from the topic sources."""
    safe_count = max(3, min(count, 25))
    mix_rule = (
        "Mezcla preguntas de opción múltiple ('mcq' con 4 opciones claras) y 2 o 3 preguntas de respuesta corta ('short')."
        if include_short
        else "Todas las preguntas deben ser de opción múltiple ('mcq') con 4 opciones claras."
    )
    prompt = (
        f"Tema de estudio: '{topic_title}'. "
        f"Genera {safe_count} preguntas tipo prueba de nivel examen. {mix_rule} "
        "Asegúrate de que en 'mcq', correct_answer coincida exactamente con una de las 4 opciones. "
        "Formatea toda fórmula o expresión matemática/química con LaTeX ($...$ con \\frac{}{} y subíndices), "
        "y en 'explanation' muestra paso a paso cómo se usa o sustituye la fórmula cuando aplique."
    )
    result = _run_topic_generation(
        api_key,
        model_name,
        sources,
        prompt,
        QuizOutput,
        0.3,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
    )
    normalized: list[QuizQuestionItem] = []
    for q in result.questions:
        if q.q_type == "mcq":
            if len(q.options) < 2:
                q.q_type = "short"
                q.options = []
            elif q.correct_answer not in q.options:
                q.options = [q.correct_answer, *[o for o in q.options[:3] if o != q.correct_answer]]
        else:
            q.options = []
        normalized.append(q)
    return normalized


def evaluate_short_answer(
    api_key: str,
    model_name: str,
    question: str,
    expected_answer: str,
    user_answer: str,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> ShortAnswerEvalOutput:
    """Evaluate a student's short answer against the expected concept."""
    clean_answer = (user_answer or "").strip()
    if not clean_answer:
        return ShortAnswerEvalOutput(
            is_correct=False,
            feedback=f"No escribiste respuesta. Respuesta esperada: {expected_answer}",
        )
    prompt = (
        f"Pregunta: {question}\n"
        f"Respuesta esperada de referencia: {expected_answer}\n"
        f"Respuesta del estudiante: {clean_answer}\n\n"
        "Evalúa si el estudiante captó la idea correcta aunque use otras palabras. "
        "Sé justo pero exigente con conceptos clave."
    )
    resolved = _resolve_provider(api_key, provider)
    if resolved == "nvidia":
        return _nvidia_generate_structured(
            api_key,
            model_name,
            None,
            prompt,
            ShortAnswerEvalOutput,
            0.1,
            nvidia_requester,
            fallback_used=fallback_used,
        )

    clean_key = _require_key(api_key, "gemini")
    client = (client_factory or _default_client_factory)(clean_key)
    try:
        return _gemini_generate_with_fallback(
            client, model_name, [prompt], ShortAnswerEvalOutput, 0.1, fallback_used=fallback_used
        )
    except AIUserError:
        raise
    except Exception as exc:
        raise _translate_ai_error(exc, "gemini") from exc


def generate_mind_map(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> MindMapOutput:
    """Generate a structured 3-level mind map from the selected study sources."""
    prompt = (
        f"Tema de estudio: '{topic_title}'. "
        "Construye un mapa mental jerárquico claro para estudiar una prueba: "
        "define el nodo central, entre 3 y 6 ramas principales y 2 a 5 subtemas por rama con explicación corta "
        "y palabras clave relevantes. Si hay fórmulas o reacciones clave, escríbelas con LaTeX ($...$ con \\frac{}{}) "
        "y explica en 'detail' cómo se aplica la fórmula y qué representa cada símbolo."
    )
    return _run_topic_generation(
        api_key,
        model_name,
        sources,
        prompt,
        MindMapOutput,
        0.25,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
    )


_FRAC_HELPER_CSS = (
    "<style>"
    ".frac{display:inline-flex;flex-direction:column;align-items:center;vertical-align:middle;margin:0 3px;line-height:1.15}"
    ".frac .num{border-bottom:1.5px solid currentColor;padding:0 4px 2px}"
    ".frac .den{padding:2px 4px 0}"
    "</style>"
)


def _strip_code_fences(raw_html: str) -> str:
    text = (raw_html or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    if "<html" not in text.lower():
        text = f"<!DOCTYPE html><html lang='es'><head><meta charset='UTF-8'></head><body>{text}</body></html>"
    if 'class="frac"' in text and ".frac" not in text and "</head>" in text.lower():
        text = re.sub(r"</head>", f"{_FRAC_HELPER_CSS}</head>", text, count=1, flags=re.IGNORECASE)
    return text


def generate_interactive_site(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> InteractiveSiteOutput:
    """Generate a self-contained interactive study site in pink, white, and green."""
    prompt = (
        f"Tema de estudio: '{topic_title}'. "
        "Crea una mini página web educativa e interactiva (estilo guía interactiva de NotebookLM) en español, "
        "100% autocontenida en un solo documento HTML5 (sin enlaces externos ni CDNs, todo CSS y JS dentro de la página). "
        "Usa una paleta visual limpia en Rosado (#db2777 / #fce7f3), Blanco (#ffffff / #fff8fa) y Verde (#16a34a / #dcfce7). "
        "Incluye secciones claras según las fuentes: pestañas o filtros por subtema, tarjetas desplegables (acordeones) "
        "para definiciones/procesos, una tabla comparativa o pasos visuales y 3 a 5 mini preguntas interactivas de autoevaluación "
        "con retroalimentación inmediata en JavaScript. No uses alert() ni prompt(). "
        "MUY IMPORTANTE SOBRE FÓRMULAS EN ESTE HTML: como no hay librerías externas en el HTML descargado, "
        "NO dejes sintaxis LaTeX cruda como $...$, $$...$$ ni \\frac{}{} en el HTML. En su lugar, representa TODAS las fracciones "
        "apiladas con HTML y CSS puro usando "
        "<span class=\"frac\"><span class=\"num\">numerador</span><span class=\"den\">denominador</span></span> "
        "(.frac{display:inline-flex;flex-direction:column;align-items:center;vertical-align:middle} "
        "y .num con border-bottom), usa <sub> y <sup> para subíndices/superíndices químicos (ej. H<sub>3</sub>O<sup>+</sup>, NaHCO<sub>3</sub>) "
        "y flechas Unicode (→, ⇌). Si el tema tiene fórmulas, agrega una sección destacada 'Fórmulas clave y cómo usarlas' "
        "con variables, pasos para aplicar cada fórmula y un ejemplo resuelto."
    )
    result = _run_topic_generation(
        api_key,
        model_name,
        sources,
        prompt,
        InteractiveSiteOutput,
        0.35,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
    )
    result.html_content = _strip_code_fences(result.html_content)
    return result


def _normalize_for_search(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _extract_search_tokens(text: str) -> list[str]:
    norm = _normalize_for_search(text)
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"[a-z0-9]{2,}", norm):
        if raw in _CHAT_STOPWORDS or raw in seen:
            continue
        seen.add(raw)
        tokens.append(raw)
    return tokens


def _split_text_chunks(text: str, max_chars: int = CHAT_CHUNK_CHARS) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text or "") if p.strip()]
    if len(paragraphs) <= 1 and len(text or "") > max_chars:
        paragraphs = [p.strip() for p in (text or "").splitlines() if p.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for para in paragraphs:
        if len(para) > max_chars:
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_len = [], 0
            for start in range(0, len(para), max_chars):
                chunks.append(para[start : start + max_chars])
            continue
        added = len(para) + (2 if buf else 0)
        if buf and buf_len + added > max_chars:
            chunks.append("\n\n".join(buf))
            buf, buf_len = [para], len(para)
        else:
            buf.append(para)
            buf_len += added
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def _select_relevant_chat_sources(sources: list[dict], question: str, history: list[dict]) -> list[dict]:
    if not sources:
        raise AIUserError("Primero agrega al menos un texto, PDF o imagen al tema.")

    query_tokens = _extract_search_tokens(question)
    if len(query_tokens) <= 2 and history:
        prev_context = " ".join(str(m.get("content") or "") for m in history[-2:])
        for tok in _extract_search_tokens(prev_context):
            if tok not in query_tokens:
                query_tokens.append(tok)

    passthrough_sources: list[dict] = []
    chunk_records: list[dict] = []
    text_filenames: dict[int, str] = {}

    for src_idx, src in enumerate(sources):
        kind = src.get("kind", "text")
        filename = src.get("filename", "material")
        extracted_text = (src.get("extracted_text") or "").strip()
        if kind == "image" or (kind == "pdf" and not extracted_text):
            passthrough_sources.append(src)
            continue
        if not extracted_text:
            continue
        text_filenames[src_idx] = filename
        norm_filename = _normalize_for_search(filename)
        for chunk_idx, chunk in enumerate(_split_text_chunks(extracted_text)):
            norm_chunk = _normalize_for_search(chunk)
            chunk_words = set(re.findall(r"[a-z0-9]{2,}", norm_chunk))
            chunk_records.append(
                {
                    "src_idx": src_idx,
                    "chunk_idx": chunk_idx,
                    "filename": filename,
                    "norm_filename": norm_filename,
                    "text": chunk,
                    "norm_text": norm_chunk,
                    "words": chunk_words,
                }
            )

    if not chunk_records:
        return passthrough_sources

    total_chunks = len(chunk_records)
    doc_freq = {
        tok: sum(1 for rec in chunk_records if tok in rec["words"] or (len(tok) >= 4 and tok in rec["norm_text"]))
        for tok in query_tokens
    }
    for rec in chunk_records:
        score = 0.0
        for tok in query_tokens:
            idf = math.log((total_chunks + 1.0) / (1.0 + doc_freq[tok])) + 1.0
            if tok in rec["words"]:
                score += 2.0 * idf
            elif len(tok) >= 4 and tok in rec["norm_text"]:
                score += 1.2 * idf
            if tok in rec["norm_filename"]:
                score += 0.8 * idf
        rec["score"] = score

    positive = [rec for rec in chunk_records if rec["score"] > 0]
    selected_by_source: dict[int, list[dict]] = {}
    used_chars = 0

    if positive:
        positive.sort(key=lambda r: (-r["score"], r["src_idx"], r["chunk_idx"]))
        for rec in positive:
            per_file = selected_by_source.setdefault(rec["src_idx"], [])
            if len(per_file) >= 4 and len(text_filenames) > 1:
                continue
            chunk_len = len(rec["text"])
            if used_chars + chunk_len > CHAT_MAX_CONTEXT_CHARS and used_chars > 0:
                if used_chars >= CHAT_MAX_CONTEXT_CHARS - 200:
                    break
                continue
            per_file.append(rec)
            used_chars += chunk_len
    else:
        per_file_cap = max(800, CHAT_MAX_CONTEXT_CHARS // max(1, len(text_filenames)))
        for src_idx in text_filenames:
            first_chunks = [r for r in chunk_records if r["src_idx"] == src_idx]
            file_used = 0
            for rec in first_chunks:
                if used_chars + len(rec["text"]) > CHAT_MAX_CONTEXT_CHARS or file_used >= per_file_cap:
                    break
                selected_by_source.setdefault(src_idx, []).append(rec)
                used_chars += len(rec["text"])
                file_used += len(rec["text"])

    compact_text_sources: list[dict] = []
    for src_idx, recs in selected_by_source.items():
        if not recs:
            continue
        recs.sort(key=lambda r: r["chunk_idx"])
        joined = "\n\n[...]\n\n".join(r["text"] for r in recs)
        compact_text_sources.append(
            {
                "kind": "text",
                "filename": text_filenames[src_idx],
                "extracted_text": joined,
            }
        )

    return [*compact_text_sources, *passthrough_sources]


def answer_topic_question(
    api_key: str,
    model_name: str,
    topic_title: str,
    sources: list[dict],
    question: str,
    history: list[dict] | None = None,
    provider: str = "",
    client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    fallback_used: list[str] | None = None,
) -> TopicChatOutput:
    """Answer a student's question quickly using only relevant chunks from marked study sources."""
    clean_question = (question or "").strip()
    if not clean_question:
        raise AIUserError("Escribe una pregunta para conversar con la IA.")

    recent = (history or [])[-4:]
    compact_sources = _select_relevant_chat_sources(sources, clean_question, recent)

    history_lines: list[str] = []
    for item in recent:
        who = "Estudiante" if item.get("role") == "user" else "Tutor"
        text = str(item.get("content") or "").strip()[:450]
        if text:
            history_lines.append(f"{who}: {text}")
    history_block = "\n".join(history_lines) if history_lines else "(Sin mensajes previos)"

    prompt = (
        f"Tema de estudio: '{topic_title}'.\n"
        f"Historial reciente:\n{history_block}\n\n"
        f"Pregunta actual: {clean_question}\n\n"
        "Responde de forma ágil y clara basándote ÚNICAMENTE en los documentos anteriores (indica el nombre exacto del "
        "archivo en source_hint). Si algo no aparece en ellos, dilo brevemente sin inventar información externa. "
        "Si explicas fórmulas, usa LaTeX ($...$ o $$...$$ con \\frac{}{}) paso a paso."
    )
    return _run_topic_generation(
        api_key,
        model_name,
        compact_sources,
        prompt,
        TopicChatOutput,
        0.2,
        provider,
        client_factory,
        nvidia_requester,
        fallback_used=fallback_used,
        system_instruction=CHAT_STRICT_SYSTEM_INSTRUCTION,
        max_tokens=CHAT_MAX_TOKENS,
        compact_for_tools=False,
    )
