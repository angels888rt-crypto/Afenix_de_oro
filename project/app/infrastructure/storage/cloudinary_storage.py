"""Utilidad para subir imágenes a Cloudinary.

Requiere las siguientes variables de entorno:
- CLOUDINARY_CLOUD_NAME
- CLOUDINARY_API_KEY
- CLOUDINARY_API_SECRET

Si no están configuradas, se lanza RuntimeError con un mensaje claro.
"""
from typing import Optional

import cloudinary
import cloudinary.uploader


def _ensure_configured() -> None:
    """Configura Cloudinary con las variables de entorno."""
    cloud_name = os_getenv("CLOUDINARY_CLOUD_NAME")
    api_key = os_getenv("CLOUDINARY_API_KEY")
    api_secret = os_getenv("CLOUDINARY_API_SECRET")

    if not cloud_name or not api_key or not api_secret:
        raise RuntimeError(
            "Cloudinary no está configurado. Define CLOUDINARY_CLOUD_NAME, "
            "CLOUDINARY_API_KEY y CLOUDINARY_API_SECRET en las variables de entorno."
        )

    cloudinary.config(
        cloud_name=cloud_name,
        api_key=api_key,
        api_secret=api_secret,
        secure=True,
    )


def os_getenv(key: str) -> Optional[str]:
    """Wrapper alrededor de os.getenv para evitar importar os en cada módulo."""
    import os

    return os.getenv(key)


def upload_image(file_bytes: bytes, folder: str = "afenix", resource_type: str = "image") -> str:
    """Sube una imagen a Cloudinary y devuelve la URL segura.

    Args:
        file_bytes: Contenido binario de la imagen.
        folder: Carpeta dentro de Cloudinary.
        resource_type: Tipo de recurso (image, video, raw).

    Returns:
        URL segura (https) de la imagen subida.
    """
    _ensure_configured()
    result = cloudinary.uploader.upload(
        file_bytes,
        folder=folder,
        resource_type=resource_type,
    )
    return result.get("secure_url")


def delete_image(public_id: str) -> None:
    """Elimina una imagen de Cloudinary por su public_id."""
    _ensure_configured()
    try:
        cloudinary.uploader.destroy(public_id, resource_type="image")
    except Exception:
        pass


def extract_public_id(url: str) -> Optional[str]:
    """Extrae el public_id de una URL de Cloudinary."""
    if not url or "cloudinary.com" not in url:
        return None
    try:
        # URL típica: https://res.cloudinary.com/CLOUD_NAME/image/upload/v123/folder/file.jpg
        parts = url.split("/upload/")
        if len(parts) < 2:
            return None
        after = parts[1]
        # Quitar versión (v123/) si existe
        if after.startswith("v") and "/" in after:
            after = after.split("/", 1)[1]
        # Quitar extensión
        public_id = after.rsplit(".", 1)[0]
        return public_id
    except Exception:
        return None
