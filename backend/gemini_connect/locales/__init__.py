"""UI catalogs live in Python modules so setuptools includes them in the wheel."""

from .en import MESSAGES as ENGLISH
from .zh_cn import MESSAGES as SIMPLIFIED_CHINESE

CATALOGS = {"en": ENGLISH, "zh-CN": SIMPLIFIED_CHINESE}
