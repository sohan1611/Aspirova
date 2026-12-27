"""Account-supplied eligibility details and their JSON storage contract."""

from core.eligibility_facts import DEGREE_LEVELS, STAGES, student_requirements

ELIGIBILITY_MODES = frozenset({"show", "hide_conflicts", "stated_only"})
ELIGIBILITY_KEYS = (
    "stage",
    "degree",
    "work_authorization",
    "preferred_locations",
    "eligibility_mode",
)
ISO_COUNTRIES = frozenset(
    (
        "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI "
        "BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN "
        "CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK "
        "FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM "
        "HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN "
        "KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK "
        "ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP "
        "NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW "
        "SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF "
        "TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI "
        "VN VU WF WS YE YT ZA ZM ZW "
    ).split()
)


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise ValueError(f"Expected text of 1 to {limit} characters")
    return value.strip()


def _enum(value, choices):
    if not isinstance(value, str) or value not in choices:
        raise ValueError("Invalid eligibility selection")
    return value


def _items(value, limit, clean):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"Expected at most {limit} entries")
    return list(dict.fromkeys(clean(item) for item in value))


def validate_eligibility_details(profile):
    validators = {
        "stage": lambda value: _enum(value, STAGES),
        "degree": lambda value: _enum(value, DEGREE_LEVELS),
        "work_authorization": lambda value: _items(
            value, 12, lambda code: _enum(_text(code, 2).upper(), ISO_COUNTRIES)
        ),
        "preferred_locations": lambda value: _items(value, 10, lambda item: _text(item, 80)),
        "eligibility_mode": lambda value: _enum(value, ELIGIBILITY_MODES),
    }
    return {
        key: None if profile[key] is None else validate(profile[key])
        for key, validate in validators.items()
        if key in profile
    }


def merge_field_profile(stored, patch):
    if patch is None:
        return None
    stored = stored if isinstance(stored, dict) else {}
    keys = ("stream", "divisions", "interests", "country", *ELIGIBILITY_KEYS)
    return {**{key: stored[key] for key in keys if key in stored}, **patch}


def reader_requirements(user):
    """Country alone is an established browsing preference, not an eligibility profile."""
    profile = user.field_profile if isinstance(user.field_profile, dict) else {}
    if not (
        user.college
        or user.graduation_year
        or any(profile.get(key) for key in ("stage", "degree", "work_authorization"))
    ):
        return {}
    return student_requirements(
        grad_year=user.graduation_year,
        stage=profile.get("stage"),
        degree=profile.get("degree"),
        campus=user.college,
        country=profile.get("country"),
        authorization=profile.get("work_authorization"),
    )
