"""Known-good synthetic example. Matching DDR generation is not full compatibility."""
CATALOG={"b760m-a":"DDR5","b760m-a-d4":"DDR4"}
def check(sku,typed,ram):
    unknown=("needs_confirmation",None)
    if ram not in {"DDR4","DDR5"}:
        return unknown
    if typed is not None:
        label=" ".join(typed.lower().split()).removeprefix("asus ")
        if label != "prime b760m-a d4" or sku not in (None,"b760m-a-d4"):
            return unknown
        sku="b760m-a-d4"
    if sku not in CATALOG:
        return unknown
    return ("same_generation","generation_only") if CATALOG[sku]==ram else ("different_generation",None)
