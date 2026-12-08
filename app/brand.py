"""Shared Cash Flow Engine wordmark."""

from pathlib import Path

BRAND_LOGO_PATH = Path(__file__).parent / "assets" / "cash-flow-engine-logo.png"
BRAND_LOGO_URL = "/brand/cash-flow-engine-logo.png"
BRAND_LOGO_IMG = (
    f'<img class="cfe-brand-logo" src="{BRAND_LOGO_URL}" alt="Cash Flow Engine" '
    'width="288" height="44">'
)
