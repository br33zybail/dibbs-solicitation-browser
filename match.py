"""How a vendor finds their RFQs: paste a line card, get a ranked list with reasons.

A vendor already has a list of what they sell (NSNs, supply classes, part names).
We read whatever they paste, then score every open RFQ against it and say why.
"""
import re

NSN_RE = re.compile(r"\b(\d{4})-?(\d{2})-?(\d{3})-?(\d{4})\b")
FSC_RE = re.compile(r"\b\d{4}\b")

# The weights are the product decision. Exact part beats supply class beats a word match.
POINTS = {
    "nsn": 100,        # an NSN on the vendor's own list: they have quoted or made this exact part
    "fsc": 40,         # a supply class the vendor named
    "adjacent": 25,    # same supply class as an NSN they sell: likely within reach
    "keyword": 30,     # their word appears in the item name
    "extra_keyword": 10,
    "starred": 15,     # same class as RFQs they starred: the list learns from triage
    "setaside": 10,    # small-business set-aside, only added on top of a real match
}


def parse_profile(text):
    """Pull NSNs, 4-digit supply classes and keywords out of free text."""
    nsns = {"".join(m) for m in NSN_RE.findall(text)}
    rest = NSN_RE.sub(" ", text)
    fscs = set(FSC_RE.findall(rest))
    rest = re.sub(r"\b(fsc|nsn|niin)\b|[:#]", " ", FSC_RE.sub(" ", rest), flags=re.I)
    keywords = []
    for part in re.split(r"[,;\n]+", rest):
        word = " ".join(part.split()).upper()
        if len(word) >= 3 and word not in keywords:
            keywords.append(word)
    return {
        "nsns": sorted(nsns),
        "fscs": sorted(fscs),
        "adjacent": sorted({n[:4] for n in nsns} - fscs),
        "keywords": keywords,
    }


def score(rfq, profile, small_business, starred_fscs):
    """Return (points, reasons). Reasons are shown to the vendor, so each one is a plain phrase."""
    reasons = []
    fsc = rfq["fsc"]
    if rfq["nsn"] in profile["nsns"]:
        reasons.append(["NSN on your list", POINTS["nsn"]])
    elif fsc and fsc in profile["fscs"]:
        reasons.append(["Class %s" % fsc, POINTS["fsc"]])
    elif fsc and fsc in profile["adjacent"]:
        reasons.append(["Same class as a part you sell", POINTS["adjacent"]])

    hits = [k for k in profile["keywords"] if k in rfq["item"].upper()]
    for i, k in enumerate(hits[:3]):
        reasons.append(["“%s”" % k.lower(), POINTS["keyword"] if i == 0 else POINTS["extra_keyword"]])

    # Starring teaches the list. Do not count an RFQ's own star as evidence for itself.
    others = starred_fscs.get(fsc, 0) - (1 if rfq["status"] == "star" else 0)
    if fsc and others > 0:
        reasons.append(["Like RFQs you starred", POINTS["starred"]])

    if reasons and small_business and rfq["setaside"] != "N":
        reasons.append(["Small-business set-aside", POINTS["setaside"]])

    return sum(r[1] for r in reasons), reasons


# Federal Supply Groups: the first two digits of an NSN.
FSG = {
    "10": "Weapons", "11": "Nuclear ordnance", "12": "Fire control", "13": "Ammunition and explosives",
    "14": "Guided missiles", "15": "Aircraft structures", "16": "Aircraft components",
    "17": "Aircraft launch and ground handling", "18": "Space vehicles", "19": "Ships and small craft",
    "20": "Ship and marine equipment", "22": "Railway equipment", "23": "Vehicles and trailers",
    "24": "Tractors", "25": "Vehicle components", "26": "Tires and tubes", "28": "Engines and turbines",
    "29": "Engine accessories", "30": "Power transmission", "31": "Bearings", "32": "Woodworking machinery",
    "34": "Metalworking machinery", "35": "Service and trade equipment", "36": "Special industry machinery",
    "37": "Agricultural machinery", "38": "Construction and mining equipment", "39": "Materials handling",
    "40": "Rope, cable, chain and fittings", "41": "Refrigeration and air conditioning",
    "42": "Fire, rescue and safety equipment", "43": "Pumps and compressors", "44": "Furnaces and dryers",
    "45": "Plumbing and heating", "46": "Water purification", "47": "Pipe, tubing, hose and fittings",
    "48": "Valves", "49": "Maintenance and repair shop equipment", "51": "Hand tools", "52": "Measuring tools",
    "53": "Hardware and abrasives", "54": "Prefabricated structures", "55": "Lumber and millwork",
    "56": "Construction materials", "58": "Communication and detection equipment", "59": "Electrical and electronic components",
    "60": "Fiber optics", "61": "Electric wire and power equipment", "62": "Lighting", "63": "Alarm and signal systems",
    "65": "Medical and dental", "66": "Instruments and lab equipment", "67": "Photographic equipment",
    "68": "Chemicals", "69": "Training aids", "70": "IT equipment", "71": "Furniture", "72": "Furnishings",
    "73": "Food preparation equipment", "74": "Office machines", "75": "Office supplies", "76": "Books and maps",
    "77": "Musical instruments", "78": "Recreational equipment", "79": "Cleaning equipment",
    "80": "Brushes, paints and adhesives", "81": "Containers and packaging", "83": "Textiles and leather",
    "84": "Clothing and individual equipment", "85": "Toiletries", "87": "Agricultural supplies",
    "88": "Live animals", "89": "Subsistence", "91": "Fuels and lubricants", "93": "Nonmetallic fabricated materials",
    "94": "Nonmetallic crude materials", "95": "Metal bars, sheets and shapes", "96": "Ores and minerals",
    "99": "Miscellaneous",
}
