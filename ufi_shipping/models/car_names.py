"""Reading car names, chassis and container numbers the way people type them in WhatsApp and Excel."""
import re
import unicodedata

# what people write -> (make, model). Only used when the model is not in the list yet.
KNOWN = {
    "Toyota": "Hiace, Harrier, Land Cruiser, Land Cruiser Prado, Prado, Alphard, Vellfire, Ist, Succeed, Probox, Dyna, "
              "Toyoace, Prius, Aqua, Vitz, Yaris, Corolla, Corolla Fielder, Corolla Axio, Fielder, Axio, Allion, "
              "Premio, Mark X, Crown, Noah, Voxy, Wish, Sienta, Rush, Raize, RAV4, Vanguard, Hilux, Regius Ace, "
              "Townace, Liteace, Coaster, Passo, Ractis, Porte, Spade, Auris, Camry, C-HR, Estima, Isis, Belta",
    "Nissan": "X-Trail, Serena, Note, March, NV200, NV350 Caravan, Caravan, AD Van, Wingroad, Juke, Tiida, Sylphy, "
              "Bluebird Sylphy, Teana, Murano, Elgrand, Navara, Patrol, Vanette, Cube, Leaf, Skyline, Dualis, "
              "Latio, Atlas, Kicks, Dayz, Civilian",
    "Honda": "Fit, Vezel, Freed, Stepwgn, Odyssey, Civic, Accord, CR-V, Grace, Shuttle, Insight, Airwave, Stream, "
             "N-Box, Fit Shuttle",
    "Mazda": "Demio, Axela, Atenza, CX-3, CX-5, CX-7, CX-8, Premacy, Bongo, Biante, Verisa, Titan, MPV",
    "Mitsubishi": "Outlander, Pajero, Pajero Mini, Delica, RVR, Canter, Fuso, Fuso Fighter, Lancer, Colt, Minicab, "
                  "Mirage, Eclipse Cross, Rosa",
    "Subaru": "Forester, Impreza, Legacy, Outback, XV, Levorg, Exiga, Sambar",
    "Suzuki": "Swift, Jimny, Every, Carry, Wagon R, Alto, Escudo, Solio, Hustler, Spacia, SX4",
    "Daihatsu": "Hijet, Mira, Move, Tanto, Terios, Boon, Rocky",
    "Isuzu": "Elf, Forward, Giga, Mu-X, D-Max",
    "Hino": "Ranger, Dutro, Profia, Liesse",
    "Lexus": "RX, NX, LX, GX, CT, IS, ES, LS, UX",
}
ALIASES = {"advan": ("Nissan", "AD Van"), "ad": ("Nissan", "AD Van"), "stepwagon": ("Honda", "Stepwgn"),
           "landcruiserprado": ("Toyota", "Land Cruiser Prado"), "toyoacetruck": ("Toyota", "Toyoace"),
           "hiacevan": ("Toyota", "Hiace"), "xtrail": ("Nissan", "X-Trail"), "rav": ("Toyota", "RAV4")}
# chassis codes that are always a hybrid or electric car; the person can still change it
HYBRID_CODES = ("ZVW", "NHP", "AHR", "GP1-", "GP2-", "GP5-", "GP6-", "GP7-", "HE12-", "HFC27-", "AYH", "ZWR", "ZWE")
ELECTRIC_CODES = ("ZE0-", "AZE0-", "ZE1-")

CHASSIS = re.compile(r"(?<![A-Z0-9-])((?=[A-Z0-9]*[A-Z])[A-Z0-9]{2,10}-[0-9]{3,8}|(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-HJ-NPR-Z0-9]{17})(?![A-Z0-9-])")
CONTAINER = re.compile(r"(?<![A-Z0-9])([A-Z]{3}[UJZ])[\s-]*([0-9]{6})[\s-]*([0-9])(?![0-9])")


def clean(text):
    """Full-width letters to normal ones, one space between words."""
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text or ""))).strip()


def key(text):
    return re.sub(r"[^a-z0-9]", "", clean(text).lower())


def known_model(name):
    """(make, model) for a car name people use, or None."""
    k = key(name)
    if k in ALIASES:
        return ALIASES[k]
    for make, models in KNOWN.items():
        for model in models.split(","):
            if k in (key(model), key(make) + key(model)):
                return make, model.strip()
    return None


def guess_fuel(chassis, name=""):
    code = clean(chassis).upper()
    if "hybrid" in (name or "").lower() or code.startswith(HYBRID_CODES):
        return "hybrid"
    return "electric" if code.startswith(ELECTRIC_CODES) else "normal"


def container_number(text):
    """The container number in a text, without spaces, or False."""
    found = CONTAINER.search(clean(text).upper())
    return "".join(found.groups()) if found else False


def container_number_problem(number):
    """Every container number ends in a check digit, so most typing mistakes can be seen."""
    text = re.sub(r"[\s-]", "", clean(number).upper())
    if not text:
        return False
    if not re.fullmatch(r"[A-Z]{4}[0-9]{7}", text):
        return "A container number has 4 letters and 7 digits, like UFIU1234560."
    values, value = {}, 10
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if value % 11 == 0:
            value += 1
        values[letter] = value
        value += 1
    total = sum((values[c] if c.isalpha() else int(c)) * 2 ** i for i, c in enumerate(text[:10]))
    if total % 11 % 10 != int(text[10]):
        return "The last digit does not fit the rest of the number, so one character is probably mistyped."
    return False
