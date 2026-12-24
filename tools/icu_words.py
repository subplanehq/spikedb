#!/usr/bin/env python3
"""Writes arterydb-icu-1.dat, the file the `icu` words of text columns need. `pkg/text/icu.blood` reads it.

    python3 -I tools/icu_words.py ICU_SEGMENTER_DATA LANCE_TOKENIZER > data/arterydb-icu-1.dat

The arguments are the sources of two crates LanceDB 0.42.1 is made with: icu_segmenter_data 2.2.0, which has
Unicode's rules for the ends of words and the dictionaries for Chinese, Japanese, Thai, Lao, Khmer and
Burmese, and lance-tokenizer 15.0.0, which has the stop words. Their licences are in data/arterydb-icu-1.LICENSE.txt.

Terms are stored, so what the file says must never change. Other data goes in a file of another name, for
another kind of word.
"""

import ast
import re
import struct
import sys
from pathlib import Path

LETTERS = 0x11_0000
BLOCK = 64
DICTIONARIES = ("cjdict", "thaidict", "laodict", "khmerdict", "burmesedict")
SCRIPTS = {"thaidict": (0xE00, 0xE7F), "laodict": (0xE80, 0xEFF), "khmerdict": (0x1780, 0x17FF), "burmesedict": (0x1000, 0x109F)}


def literals(source):
    """The byte strings in a Rust source, in order."""
    for found in re.finditer(r'b"((?:[^"\\]|\\.)*)"', source, re.S):
        yield found.start(), ast.literal_eval('b"' + found[1].replace("\n", "\\n") + '"')


def u16s(data):
    return struct.unpack(f"<{len(data) // 2}H", data)


def rules(source):
    """The kind of every character, then what follows from two kinds in a row, each as `icu.blood` describes."""
    source = source[: source.index("impl icu_provider::DataProvider")]
    parts = [data for _, data in literals(source)]
    index, data, states = u16s(parts[0]), parts[1], parts[2]
    number = lambda name: int(re.search(rf"{name}: (\d+)", source)[1])
    high_start = number("high_start")
    assert "TrieType::Small" in source

    def kind(c):
        """A lookup in ICU's `CodePointTrie` of the small type."""
        if c < 0x1000:
            return data[index[c >> 6] + (c & 63)]
        if c >= high_start:
            return data[-2]
        block = index[index[(c >> 14) + 64] + (c >> 9 & 31)]
        at = c >> 4 & 31
        if block & 0x8000:
            block = (block & 0x7FFF) + (at & ~7) + (at >> 3)
            at &= 7
            start = (index[block] << 2 + 2 * at) & 0x30000 | index[block + 1 + at]
        else:
            start = index[block + at]
        return data[start + (c & 15)]

    kinds = bytes(map(kind, range(LETTERS)))
    blocks, places = {}, []
    for at in range(0, LETTERS, BLOCK):
        places.append(blocks.setdefault(kinds[at : at + BLOCK], len(blocks)))
    count = number("property_count")
    assert len(states) == count * count
    head = bytes([count, number("last_codepoint_property"), number("sot_property"), number("eot_property"), number("complex_property")])
    return head.ljust(8, b"\0") + struct.pack(f"<{len(places)}H", *places) + b"".join(blocks) + states


def words_in(trie):
    """The words in an ICU `UCharsTrie`, without their numbers."""

    def number(at, lead, two, three):
        """Where a number whose first unit is `lead` ends, with its units after that one from `at`."""
        return at + (0 if lead < two else 1 if lead < three else 2)

    def delta(at):
        first = trie[at]
        if first < 0xFC00:
            return at + 1, first
        if first == 0xFFFF:
            return at + 3, trie[at + 1] << 16 | trie[at + 2]
        return at + 2, first - 0xFC00 << 16 | trie[at + 1]

    todo, branches = [(0, ())], []
    while todo or branches:
        if branches:
            at, length, word = branches.pop()
            if length > 5:
                at, by = delta(at + 1)
                branches += [(at + by, length // 2, word), (at, length - length // 2, word)]
                continue
            for _ in range(length - 1):
                unit, lead = trie[at], trie[at + 1]
                at = number(at + 2, lead & 0x7FFF, 0x4000, 0x7FFF)
                if lead & 0x8000:
                    yield word + (unit,)
                else:
                    # The number says how far to go on.
                    low = lead & 0x7FFF
                    by = low if low < 0x4000 else low - 0x4000 << 16 | trie[at - 1] if low < 0x7FFF else trie[at - 2] << 16 | trie[at - 1]
                    todo.append((at + by, word + (unit,)))
            todo.append((at + 1, word + (trie[at],)))
            continue
        at, word = todo.pop()
        lead = trie[at]
        at += 1
        if lead >= 0x40:
            yield word
            if lead & 0x8000:
                continue
            at = number(at, lead, 0x4040, 0x7FC0)
            lead &= 0x3F
        if lead < 0x30:
            if lead == 0:
                lead = trie[at]
                at += 1
            branches.append((at, lead + 1, word))
        else:
            length = lead - 0x30 + 1
            todo.append((at + length, word + tuple(trie[at : at + length])))


def graph(words):
    """The words as the smallest graph of their letters: words that end alike share that end.

    A state is a `u16` of how many letters can follow, and for each, ascending, three bytes of the letter times
    two, plus one if it ends a word, and three of where the next state starts, or 0 if there is none.
    """
    out, seen = bytearray(b"\0\0\0"), {}

    def put(state):
        entries = b"".join(
            (ord(letter) * 2 + ends).to_bytes(3, "little") + (put(after) if after else 0).to_bytes(3, "little")
            for letter, (ends, after) in sorted(state.items())
        )
        if entries not in seen:
            seen[entries] = len(out)
            out.extend(struct.pack("<H", len(state)) + entries)
        return seen[entries]

    root = {}
    for word in words:
        state = root
        for letter in word[:-1]:
            state = state.setdefault(letter, [0, {}])[1]
        state.setdefault(word[-1], [0, {}])[0] = 1
    out[0:3] = put(root).to_bytes(3, "little")
    assert len(out) < 1 << 24
    return bytes(out)


def dictionaries(sources):
    """In the order of `DICTIONARIES`, told apart by their letters."""
    found = {}
    for source in sources:
        for _, data in literals(source):
            if len(data) < 10_000:
                continue  # the names
            words = {struct.pack(f"<{len(w)}H", *w).decode("utf-16-le") for w in words_in(u16s(data))}
            seen = "".join(sorted(words)[: len(words) // 2])
            name = next((n for n, (low, high) in SCRIPTS.items() if all(low <= ord(c) <= high or ord(c) < 0x80 for c in seen[-1000:])), "cjdict")
            assert name not in found
            found[name] = words
    for name in DICTIONARIES:
        print(name, len(found[name]), "words", file=sys.stderr)
    return [graph(found[name]) for name in DICTIONARIES]


def stop_words(lance):
    """Those LanceDB drops from `icu` words: a `u32` of how many, where each ends as `u32`, and the words, sorted."""
    lists, dropped = {}, set()
    for path in sorted((lance / "src/stop_word_filter").glob("*.rs")):
        for name, body in re.findall(r"const ([A-Z_]+): &\[&str\] =\s*&\[(.*?)\];", path.read_text(), re.S):
            body = re.sub(r"//[^\n]*", "", body)
            words = {w.encode() for w in re.findall(r'"([^"]*)"', body)}
            if name == "UNION_EXCLUSIONS":
                dropped |= words
            else:
                assert name not in lists
                lists[name] = words
    source = (lance / "src/stop_word_filter.rs").read_text()
    used = re.findall(r"::([A-Z]+),", source[source.index("fn all_stop_words") : source.index(".into_iter()")])
    assert len(used) == 21
    words, ends, at = sorted(set().union(*(lists[name] for name in used)) - dropped), [], 0
    for word in words:
        at += len(word)
        ends.append(at)
    return struct.pack(f"<{len(ends) + 1}I", len(ends), *ends) + b"".join(words)


if __name__ == "__main__":
    icu, lance = Path(sys.argv[1]) / "data", Path(sys.argv[2])
    read = lambda name: (icu / f"segmenter_{name}_v1.rs.data").read_bytes().decode()
    parts = [rules(read("break_word")), rules(read("break_grapheme_cluster"))]
    parts += dictionaries([read("dictionary_auto"), read("dictionary_extended")]) + [stop_words(lance)]
    head = b"ARTERYI1"
    at = len(head) + 4 * len(parts)
    for part in parts:
        at += len(part)
        head += struct.pack("<I", at)
    sys.stdout.buffer.write(head + b"".join(parts))
    print([len(p) for p in parts], at, file=sys.stderr)
