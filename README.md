# EstudioIA — Asistente de estudio para Windows

Aplicación de escritorio para Windows (Python + Flask + PyWebView + SQLite + Google Gemini / NVIDIA NIM API) diseñada para estudiar textos, PDFs e imágenes de temarios mediante resúmenes clave, mapas mentales, tarjetas de estudio, quizzes, sites interactivos y repaso de fallos.

## Carpeta de materiales por materias

Por defecto, la app busca una carpeta `Materiales` junto a `EstudioIA.exe` (también puedes cambiar esa ruta desde **Ajustes de IA**). Cada subcarpeta dentro de `Materiales` se convierte automáticamente en un tema al abrir la app o al pulsar **Sincronizar carpeta**:

```text
Materiales/
  ├── Biología BGU/
  │     ├── genetica.pdf
  │     └── temario.png
  └── Química Salud/
        └── estequiometria.pdf
```

Dentro de la pestaña **1. Material** puedes marcar con casillas qué archivos usar al generar con la IA (Gemini o NVIDIA NIM).

## Ejecutar en modo desarrollo

```powershell
.\.venv\Scripts\python.exe main.py
```

## Compilar el programa para otra PC con Windows

```powershell
.\.venv\Scripts\pyinstaller.exe --noconfirm estudio_ia.spec
```

Esto genera la carpeta lista para comprimir en `.zip` y enviar: `dist\EstudioIA\` (ejecutable principal: `EstudioIA.exe`).

### Preconfigurar clave de IA (opcional)

Si quieres entregar el programa con tu clave ya cargada, crea un archivo `preset_config.json` dentro de `dist\EstudioIA\` junto a `EstudioIA.exe`:

```json
{
  "provider": "nvidia",
  "api_key": "TU_CLAVE_NVAPI_O_GEMINI",
  "model_name": "",
  "update_repo": "tu-usuario/tu-repositorio"
}
```

- Usa `"provider": "nvidia"` para claves `nvapi-...` (por defecto usa `nvidia/nemotron-3.5-super-vl-120b-a12b`).
- Usa `"provider": "gemini"` para claves `AIza...` (por defecto usa `gemini-2.5-flash`).
- `"update_repo"` (opcional): repositorio público en GitHub Releases (`usuario/repo`) para que el botón **Buscar actualización** descargue nuevas versiones en la PC del estudiante.

## Publicar actualizaciones automáticas (GitHub Releases)

1. Genera el paquete limpio (sin tu clave privada `preset_config.json`) con la nueva versión:
   ```powershell
   .\build_release.ps1 -Version 1.0.1
   ```
2. En tu repositorio público de GitHub ve a **Releases → Draft a new release**, usa como tag `v1.0.1`, adjunta `release\EstudioIA-v1.0.1.zip` y publica.
3. En la app, al pulsar **Buscar actualización**, `EstudioIA` descarga el `.zip`, actualiza `EstudioIA.exe` y `_internal/` conservando `Materiales/`, `preset_config.json` y `%LOCALAPPDATA%\EstudioIA\`.

Los datos de estudio del usuario (`study.db`, archivos subidos manualmente y ajustes) se guardan en `%LOCALAPPDATA%\EstudioIA\`.

### Nota al abrir por primera vez en otro Windows

Como el ejecutable no cuenta con firma digital comercial, Windows Defender SmartScreen puede mostrar una alerta la primera vez. Basta pulsar **"Más información"** y luego **"Ejecutar de todas formas"**.
