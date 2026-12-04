import re


VERAPAMIL = "[217]verapamilhcl주사제"


VERAPAMIL_PRODUCT = "비아트리스이솝틴주"


AZITHROMYCIN_RENAME = {("2025-15", "[614]azithromycin"): "[614]azithromycin경구제"}


SPACE = re.compile(r"\s+")


def item_key(notice_no, block_identity, title):
    if block_identity == VERAPAMIL and VERAPAMIL_PRODUCT in SPACE.sub("", title):
        return VERAPAMIL + ":" + VERAPAMIL_PRODUCT
    return AZITHROMYCIN_RENAME.get((notice_no, block_identity), block_identity)
