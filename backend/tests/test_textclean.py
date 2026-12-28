from core.textclean import fix_multiline_text, fix_text, without_pictures


def test_fix_text_repairs_latin1_utf8_mojibake() -> None:
    assert fix_text("SÃ£o Paulo") == "São Paulo"


def test_fix_text_repairs_double_encoded_cjk() -> None:
    mojibake = "北京市".encode().decode("latin-1").encode().decode("latin-1")
    assert fix_text(mojibake) == "北京市"


def test_fix_text_preserves_none_and_clean_text() -> None:
    assert fix_text(None) is None
    assert fix_text("Already clean") == "Already clean"


def test_fix_text_is_idempotent() -> None:
    value = "  Agudos,   SÃ£o Paulo, Brasil  "
    fixed = fix_text(value)
    assert fix_text(fixed) == fixed


def test_fix_multiline_text_preserves_line_structure() -> None:
    value = "  First\t  line  \r\nSecond\t line   \r\n\r\n\r\n\r\nThird  "

    assert fix_text(value) == "First line Second line Third"
    assert fix_multiline_text(value) == "First line\nSecond line\n\nThird"


def test_fix_multiline_text_repairs_mojibake() -> None:
    assert fix_multiline_text("SÃ£o Paulo\nEngineering") == "São Paulo\nEngineering"


def test_fix_multiline_text_preserves_none_and_empty_text() -> None:
    assert fix_multiline_text(None) is None
    assert fix_multiline_text("") == ""


def test_fix_text_keeps_single_line_whitespace_behavior() -> None:
    assert fix_text("  Software\t\tEngineering   Intern  ") == "Software Engineering Intern"


def test_without_pictures_keeps_the_text_around_them() -> None:
    picture = "data:image/png;base64," + "iVBORw0KGgo/+" * 25_000 + "=="

    assert without_pictures(f"Before\n\n[{picture}]\n\nAfter") == "Before\n\n\n\nAfter"
    assert without_pictures(f'<img src="{picture}"><p>After</p>') == '<img src=""><p>After</p>'
    assert without_pictures("Handles data:image/png files") == "Handles data:image/png files"
    assert without_pictures(None) is None
