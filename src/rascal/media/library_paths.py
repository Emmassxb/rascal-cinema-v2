"""Resolución segura de rutas dentro de una biblioteca (anti path traversal). Sólo pathlib."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath


class UnsafePath(ValueError):
    """La ruta pedida no existe dentro de la carpeta permitida, o intenta salir de ella."""


def validate_library_root(folder: str) -> Path:
    """La carpeta de una biblioteca debe ser absoluta y existir como directorio."""
    if not folder or "\x00" in folder:
        raise UnsafePath("Ruta de biblioteca vacía o inválida")
    path = Path(folder)
    if not path.is_absolute():
        raise UnsafePath("La ruta de la biblioteca debe ser absoluta")
    if not path.is_dir():
        raise UnsafePath("La carpeta de la biblioteca no existe o no es un directorio")
    return path.resolve()


def _looks_absolute(relative: str) -> bool:
    return (PurePosixPath(relative).is_absolute() or PureWindowsPath(relative).is_absolute()
            or relative.startswith(("\\", "/")))


def resolve_inside(root: Path, relative: str) -> Path:
    """Devuelve la ruta real de un archivo dentro de ``root`` o lanza ``UnsafePath``.

    Resuelve enlaces simbólicos (``resolve``) antes de comprobar la pertenencia, así que un enlace que
    apunte fuera de la biblioteca también se rechaza."""
    if not relative or "\x00" in relative or _looks_absolute(relative):
        raise UnsafePath("Ruta relativa no válida")
    try:
        root_real = root.resolve(strict=True)
        candidate = (root_real / relative).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise UnsafePath("El archivo no existe") from exc
    if candidate == root_real or root_real not in candidate.parents:
        raise UnsafePath("La ruta sale de la biblioteca")
    if not candidate.is_file():
        raise UnsafePath("No es un archivo")
    return candidate
