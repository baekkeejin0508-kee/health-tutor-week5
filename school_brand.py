"""Shared school branding for both HEALTH QUEST deployments."""

from base64 import b64encode
from functools import cache
from pathlib import Path


# Emblem cropped from the school's official symbols page: https://smh.sen.hs.kr/96131/subMenu.do
SCHOOL_LOGO = Path(__file__).with_name("school_emblem.png")
SCHOOL_NAME = "서울의료보건고등학교"


@cache
def school_logo_html(size: int = 48) -> str:
    encoded = b64encode(SCHOOL_LOGO.read_bytes()).decode("ascii")
    return (
        f'<img src="data:image/png;base64,{encoded}" alt="{SCHOOL_NAME} 교표" '
        f'width="{size}" height="{size}" '
        'style="object-fit:contain;background:#fff;border-radius:22%;flex:none">'
    )
