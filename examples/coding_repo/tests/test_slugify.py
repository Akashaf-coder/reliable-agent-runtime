from calc import slugify


def test_slugify_basic() -> None:
    assert slugify("Hello World") == "hello-world"


def test_slugify_collapses_separators() -> None:
    assert slugify("  A  B!! ") == "a-b"
