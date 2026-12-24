"""Prints the table in pkg/text/fold.blood, from Python's Unicode data (15.1 when it was made).

A letter or digit folds to the ASCII in its compatibility decomposition, as in LanceDB, which also
folds a few letters that have none. The table is stored in nothing but decides what terms are, so
printing a different one is a change of format: see docs/format.md.
"""
import unicodedata

SPECIAL = {
    "ß": "ss", "ẞ": "SS", "Æ": "AE", "æ": "ae", "Œ": "OE", "œ": "oe", "Ø": "O", "ø": "o", "Ł": "L", "ł": "l",
    "Đ": "D", "Ð": "D", "đ": "d", "ð": "d", "Þ": "TH", "þ": "th", "Ħ": "H", "ħ": "h", "Ŧ": "T", "ŧ": "t",
    "Ŋ": "N", "ŋ": "n", "ı": "i", "ĸ": "k", "ſ": "s",
}  # fmt: skip


def fold(char: str) -> str:
    if char in SPECIAL:
        return SPECIAL[char]
    parts = (p if p.isascii() else SPECIAL.get(p, "") for p in unicodedata.normalize("NFKD", char))
    return "".join(parts) or char


def number(n: int) -> bytes:
    return bytes([n % 128 + 128]) + number(n // 128) if n >= 128 else bytes([n])


def table() -> bytes:
    folds = {c: fold(chr(c)) for c in range(0x80, 0x110000) if chr(c).isalnum() and fold(chr(c)) != chr(c)}
    out, after = b"", 0x80
    for start, text in sorted(folds.items()):
        if start < after:
            continue
        ways = [lambda i: text]
        if len(text) == 1:
            ways.append(lambda i: chr(ord(text) + i))
            if text.isalpha():
                ways.append(lambda i: text.swapcase() if i % 2 else text)
        length, how = 0, 0
        for way, expected in enumerate(ways):
            n = 0
            while folds.get(start + n) == expected(n):
                n += 1
            if n > length:
                length, how = n, way
        out += number(start - after) + number((length - 1) * 3 + how)
        out += text[:-1].encode() + bytes([ord(text[-1]) | 128])
        after = start + length
    return out


if __name__ == "__main__":
    print("".join(f"\\x{byte:02x}" for byte in table()))
