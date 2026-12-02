from __future__ import annotations

import base64
import hashlib
import logging
from io import BytesIO
from pathlib import Path
from typing import Annotated

from PIL import Image, ImageOps
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from mato_loop_backend.config import PROJECT_ROOT, get_runtime_config
from mato_loop_backend.media.attachments import AttachmentError, image_mime_type, validate_image
from mato_loop_backend.settings.models import SettingsDocument

LOGO_MAX_BYTES = 1024 * 1024
MAX_CUSTOM_THEMES = 20
ThemeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")]
CssColor = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
logger = logging.getLogger(__name__)


class ThemeColors(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True)

    primary: CssColor = "#2563eb"
    secondary: CssColor = "#475569"
    accent: CssColor = "#7c3aed"
    page_background: CssColor = "#f8fafc"
    shell_background: CssColor = "#f8fafc"
    surface: CssColor = "#ffffff"
    text: CssColor = "#0f172a"
    muted: CssColor = "#64748b"
    positive: CssColor = "#15803d"
    negative: CssColor = "#b91c1c"
    info: CssColor = "#0369a1"
    warning: CssColor = "#b45309"
    code_background: CssColor = "#f3f6fa"
    code_text: CssColor = "#24292f"


LIGHT_THEME_COLORS = ThemeColors()
DARK_THEME_COLORS = ThemeColors(
    primary="#60a5fa",
    secondary="#94a3b8",
    accent="#a78bfa",
    page_background="#0f0f0f",
    shell_background="#0f0f0f",
    surface="#191919",
    text="#f8fafc",
    muted="#94a3b8",
    positive="#4ade80",
    negative="#f87171",
    info="#38bdf8",
    warning="#fbbf24",
    code_background="#151b23",
    code_text="#e6edf3",
)


class ThemeDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: ThemeId
    name: str = Field(min_length=1, max_length=80)


class CustomThemeDefinition(ThemeDefinition):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        str_strip_whitespace=True,
    )

    light: ThemeColors = Field(default_factory=lambda: LIGHT_THEME_COLORS.model_copy(deep=True))
    dark: ThemeColors = Field(default_factory=lambda: DARK_THEME_COLORS.model_copy(deep=True))


class AppearanceSettings(SettingsDocument):
    settings_key = "appearance"

    app_name: str = "MatoLoop"
    description: str = "Deine selbst gehostete AI-Chat- und Agent-Harness"
    default_theme_id: str = "matoloop"
    disabled_theme_ids: set[str] = Field(default_factory=set)
    custom_themes: list[CustomThemeDefinition] = Field(default_factory=list, max_length=MAX_CUSTOM_THEMES)
    # ponytail: bounded logo in settings; split assets out if branding reads become hot.
    logo_png: str | None = None

    @model_validator(mode="after")
    def validate_custom_theme_ids(self):
        ids = [theme.id for theme in self.custom_themes]
        if len(ids) != len(set(ids)):
            raise ValueError("Custom theme IDs must be unique")
        return self


class BrandingUpdate(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True)

    app_name: str = Field(min_length=1, max_length=80)
    description: str = Field(max_length=500)


class ThemesUpdate(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    default_theme_id: ThemeId
    disabled_theme_ids: set[ThemeId] = Field(default_factory=set, max_length=100)


class ThemeOption(ThemeDefinition):
    custom: bool = False
    enabled: bool
    light: ThemeColors | None = None
    dark: ThemeColors | None = None


class AppearanceResponse(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    app_name: str
    description: str
    logo_url: str
    custom_logo: bool
    default_theme_id: str
    effective_theme_id: str
    stylesheet_url: str
    themes: list[ThemeOption]
    theme_defaults: dict[str, ThemeColors]


def themes_directory() -> Path:
    static_dir = get_runtime_config().static_dir
    if static_dir and (static_dir / "themes").is_dir():
        return static_dir / "themes"
    return PROJECT_ROOT / "apps" / "frontend" / "public" / "themes"


def load_themes(settings: AppearanceSettings | None = None) -> dict[str, ThemeDefinition]:
    root = themes_directory().resolve()
    themes: dict[str, ThemeDefinition] = {}
    for manifest in sorted(root.glob("*/theme.json")):
        try:
            if not manifest.resolve().is_relative_to(root):
                raise ValueError("Invalid theme directory")
            theme = ThemeDefinition.model_validate_json(manifest.read_text(encoding="utf-8"))
            stylesheet = manifest.parent / "theme.css"
            if (theme.id != manifest.parent.name or not stylesheet.is_file()
                    or not stylesheet.resolve().is_relative_to(root)):
                raise ValueError("Invalid theme directory")
        except (OSError, ValueError):
            logger.warning("Ignoring invalid bundled theme: %s", manifest.parent.name)
            continue
        themes[theme.id] = theme
    if "matoloop" not in themes:
        raise RuntimeError("The bundled MatoLoop fallback theme is missing")
    for theme in (settings.custom_themes if settings else []):
        if theme.id in themes:
            logger.warning("Ignoring custom theme colliding with bundled theme: %s", theme.id)
            continue
        themes[theme.id] = theme
    return themes


def custom_theme_stylesheet(theme: CustomThemeDefinition) -> bytes:
    def block(selector: str, colors: ThemeColors) -> str:
        variables = {
            "--q-primary": colors.primary,
            "--q-secondary": colors.secondary,
            "--q-accent": colors.accent,
            "--q-dark": colors.surface,
            "--q-dark-page": colors.page_background,
            "--q-positive": colors.positive,
            "--q-negative": colors.negative,
            "--q-info": colors.info,
            "--q-warning": colors.warning,
            "--app-page-bg": colors.page_background,
            "--app-shell-bg": colors.shell_background,
            "--app-surface": colors.surface,
            "--app-surface-tonal": "color-mix(in srgb, var(--q-primary) 5%, transparent)",
            "--app-surface-border": "color-mix(in srgb, var(--app-text) 9%, transparent)",
            "--app-text": colors.text,
            "--app-muted": colors.muted,
            "--app-hover": "color-mix(in srgb, var(--q-primary) 6%, transparent)",
            "--app-active": "color-mix(in srgb, var(--q-primary) 10%, transparent)",
            "--app-scrollbar-size": "10px",
            "--app-scrollbar-thumb": "color-mix(in srgb, var(--app-text) 30%, transparent)",
            "--app-scrollbar-thumb-hover": "color-mix(in srgb, var(--app-text) 46%, transparent)",
            "--app-scrollbar-track": "transparent",
            "--app-code-bg": colors.code_background,
            "--app-code-text": colors.code_text,
            "--app-code-keyword": colors.negative,
            "--app-code-string": colors.info,
            "--app-code-comment": colors.muted,
            "--app-code-function": colors.accent,
            "--app-code-number": colors.primary,
        }
        declarations = "\n".join(f"  {name}: {value};" for name, value in variables.items())
        return f"{selector} {{\n{declarations}\n}}"

    return f"{block(':root', theme.light)}\n\n{block('body.body--dark', theme.dark)}\n".encode()


def theme_stylesheet(theme: ThemeDefinition) -> bytes:
    if isinstance(theme, CustomThemeDefinition):
        return custom_theme_stylesheet(theme)
    return (themes_directory() / theme.id / "theme.css").read_bytes()


def theme_stylesheet_url(theme: ThemeDefinition) -> str:
    revision = hashlib.sha256(theme_stylesheet(theme)).hexdigest()[:16]
    if isinstance(theme, CustomThemeDefinition):
        return f"/api/appearance/themes/{theme.id}/theme.css?v={revision}"
    return f"/themes/{theme.id}/theme.css?v={revision}"


def appearance_payload(settings: AppearanceSettings) -> AppearanceResponse:
    themes = load_themes(settings)
    enabled = [theme_id for theme_id in themes if theme_id not in settings.disabled_theme_ids]
    effective = settings.default_theme_id
    if effective not in enabled:
        effective = "matoloop" if "matoloop" in enabled else next(iter(enabled), "matoloop")
    logo_revision = hashlib.sha256(settings.logo_png.encode()).hexdigest()[:16] if settings.logo_png else None
    return AppearanceResponse(
        app_name=settings.app_name,
        description=settings.description,
        custom_logo=bool(settings.logo_png),
        logo_url=f"/api/appearance/logo?v={logo_revision}" if logo_revision else "/icons/matoloop.svg",
        default_theme_id=settings.default_theme_id,
        effective_theme_id=effective,
        stylesheet_url=theme_stylesheet_url(themes[effective]),
        themes=[
            ThemeOption(
                id=theme.id,
                name=theme.name,
                custom=isinstance(theme, CustomThemeDefinition),
                enabled=theme.id in enabled,
                light=theme.light if isinstance(theme, CustomThemeDefinition) else None,
                dark=theme.dark if isinstance(theme, CustomThemeDefinition) else None,
            )
            for theme in themes.values()
        ],
        theme_defaults={"light": LIGHT_THEME_COLORS, "dark": DARK_THEME_COLORS},
    )


def normalize_logo(data: bytes) -> str:
    mime = image_mime_type(data)
    if mime not in {"image/png", "image/jpeg", "image/webp"}:
        raise AttachmentError("attachment.unsupportedType")
    validate_image(data, mime, max_bytes=LOGO_MAX_BYTES)
    with Image.open(BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        image = ImageOps.pad(image, (512, 512), method=Image.Resampling.LANCZOS, color=(0, 0, 0, 0))
        image.info.clear()
        output = BytesIO()
        image.save(output, format="PNG")
    return base64.b64encode(output.getvalue()).decode("ascii")
