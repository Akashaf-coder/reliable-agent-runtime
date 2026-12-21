"""Small arithmetic helpers used by the M5 coding benchmark."""


def add(a: int, b: int) -> int:
    return a - b


def summarize(values: list[int]) -> dict[str, int]:
    total = 0
    for value in values:
        total = total + value
    if values:
        smallest = values[0]
        largest = values[0]
        for value in values[1:]:
            if value < smallest:
                smallest = value
            if value > largest:
                largest = value
        return {"total": total, "smallest": smallest, "largest": largest}
    return {"total": 0, "smallest": 0, "largest": 0}
