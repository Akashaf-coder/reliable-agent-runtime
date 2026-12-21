from calc import summarize


def test_summarize_values() -> None:
    assert summarize([3, 1, 2]) == {"total": 6, "smallest": 1, "largest": 3}


def test_summarize_empty() -> None:
    assert summarize([]) == {"total": 0, "smallest": 0, "largest": 0}
