import io
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
TEXT_EXTENSIONS = {".txt", ".md"}
ALLOWED_EXTENSIONS = {".pdf", *IMAGE_MIME_TYPES.keys()}
LIBRARY_EXTENSIONS = {*ALLOWED_EXTENSIONS, *TEXT_EXTENSIONS}
MAX_FILE_BYTES = 30 * 1024 * 1024


class FileValidationError(ValueError):
    """Raised when an uploaded study file or text fails validation."""


@dataclass
class ProcessedFile:
    """Validated file metadata and extracted text ready for storage."""

    kind: str
    filename: str
    mime_type: str
    stored_path: str
    extracted_text: str
    page_count: int


@dataclass
class ProcessedText:
    """Validated pasted text ready for storage."""

    kind: str
    filename: str
    mime_type: str
    stored_path: None
    extracted_text: str
    page_count: int


def process_text_source(title: str, content: str) -> ProcessedText:
    """Validate pasted study text or syllabus notes."""
    clean_text = content.strip()
    if not clean_text:
        raise FileValidationError("El texto no puede estar vacío.")
    clean_title = title.strip() or "Apuntes pegados"
    return ProcessedText(
        kind="text",
        filename=clean_title,
        mime_type="text/plain",
        stored_path=None,
        extracted_text=clean_text,
        page_count=1,
    )


def _extract_pdf_info(raw_bytes: bytes) -> tuple[str, int]:
    try:
        reader = PdfReader(io.BytesIO(raw_bytes))
        if reader.is_encrypted:
            raise FileValidationError(
                "El PDF está protegido con contraseña. Quítale la contraseña e intenta de nuevo."
            )
        page_count = len(reader.pages)
        if page_count == 0:
            raise FileValidationError("El archivo PDF no contiene páginas.")
        chunks = [(page.extract_text() or "").strip() for page in reader.pages]
    except FileValidationError:
        raise
    except (PdfReadError, Exception) as exc:
        raise FileValidationError("El archivo PDF está dañado o no se pudo leer.") from exc

    extracted_text = "\n\n".join(c for c in chunks if c)
    return extracted_text, page_count


def _validate_image(raw_bytes: bytes) -> str:
    format_to_mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            img.verify()
    except (UnidentifiedImageError, OSError, Exception) as exc:
        raise FileValidationError("La imagen está dañada o no tiene un formato válido.") from exc
    if fmt not in format_to_mime:
        raise FileValidationError(
            "El contenido de la imagen no corresponde a PNG, JPG o WEBP válido."
        )
    return format_to_mime[fmt]


def inspect_file_bytes(
    filename: str, raw_bytes: bytes, *, allow_text_files: bool = False
) -> tuple[str, str, str, int]:
    """Validate file bytes and return (kind, mime_type, extracted_text, page_count)."""
    clean_name = Path(filename or "archivo").name
    ext = Path(clean_name).suffix.lower()
    valid_exts = LIBRARY_EXTENSIONS if allow_text_files else ALLOWED_EXTENSIONS
    if ext not in valid_exts:
        raise FileValidationError(
            "Formato no compatible. Sube archivos PDF o imágenes (.png, .jpg, .jpeg, .webp)."
        )
    if not raw_bytes:
        raise FileValidationError("El archivo está vacío.")
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise FileValidationError("El archivo supera el tamaño máximo permitido de 30 MB.")

    if ext == ".pdf":
        extracted_text, page_count = _extract_pdf_info(raw_bytes)
        return "pdf", "application/pdf", extracted_text, page_count
    if ext in TEXT_EXTENSIONS:
        try:
            text_val = raw_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            text_val = raw_bytes.decode("latin-1", errors="replace").strip()
        if not text_val:
            raise FileValidationError("El archivo de texto está vacío.")
        return "text", "text/plain", text_val, 1

    mime_type = _validate_image(raw_bytes)
    return "image", mime_type, "", 1


def process_uploaded_file(filename: str, raw_bytes: bytes, uploads_dir: Path) -> ProcessedFile:
    """Validate a PDF or image upload, extract text when available, and persist it safely."""
    clean_name = Path(filename or "archivo").name
    kind, mime_type, extracted_text, page_count = inspect_file_bytes(
        clean_name, raw_bytes, allow_text_files=False
    )

    uploads_dir.mkdir(parents=True, exist_ok=True)
    unique_name = f"{uuid.uuid4().hex[:12]}_{clean_name}"
    dest = uploads_dir / unique_name
    dest.write_bytes(raw_bytes)

    return ProcessedFile(
        kind=kind,
        filename=clean_name,
        mime_type=mime_type,
        stored_path=str(dest),
        extracted_text=extracted_text,
        page_count=page_count,
    )


def remove_stored_file(stored_path: str | None) -> None:
    """Best-effort deletion of a stored upload file."""
    if not stored_path:
        return
    try:
        Path(stored_path).unlink(missing_ok=True)
    except OSError:
        pass
