import re


VERAPAMIL = "[217]verapamilhcl주사제"


VERAPAMIL_PRODUCT = "비아트리스이솝틴주"


AZITHROMYCIN_RENAME = {("2025-15", "[614]azithromycin"): "[614]azithromycin경구제"}


PUBLISHED_PLACEMENTS = {
    ("2022-56", "[634]humanimmunoglobuling주사제"): "[634]humanimmunoglobuling주사제",
    ("2018-97", "[339]recombinantbloodoagulationfactorix-fcfusionproteineftrenonacogα주사제"):
        "[339]recombinantbloodoagulationfactorix-fcfusionproteineftrenonacogα주사제",
    ("2026-133", "[일반원칙]일회용인공누액제"): "[일반원칙]일회용인공누액제",
}


SPACE = re.compile(r"\s+")


def item_key(notice_no, block_identity, title):
    if block_identity == VERAPAMIL and VERAPAMIL_PRODUCT in SPACE.sub("", title):
        return VERAPAMIL + ":" + VERAPAMIL_PRODUCT
    if (notice_no, block_identity) in PUBLISHED_PLACEMENTS:
        return PUBLISHED_PLACEMENTS[notice_no, block_identity]
    return AZITHROMYCIN_RENAME.get((notice_no, block_identity), block_identity)
