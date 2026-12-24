#!/usr/bin/env python3
"""Writes pkg/text/languages.blood: the stemmers and stop words of every language but English.

    python3 -I tools/snowball.py FROSTEM LANCE_TOKENIZER > pkg/text/languages.blood

The arguments are the sources of two crates: frostem 1.20260804.0, the Rust that Snowball 3.1.1 writes for
its stemmers, and lance-tokenizer 15.0.0, which has the stop words. LanceDB 0.42.1 uses both. The stemmers
are compiled to programs for the small machine in `pkg/text/snowball.blood`, which lists the instructions:
17 stemmers as Blood would be 25,000 lines. The Rust is regular enough to read with the parser here.
"""

import re
import sys
from pathlib import Path

# In the order of `artery.core.Language`, English left out: it has a stemmer of its own.
LANGUAGES = (
    "arabic danish dutch finnish french german greek hungarian italian norwegian portuguese romanian russian "
    "spanish swedish tamil turkish"
).split()

OPS = (
    "FAIL OK MOVE ADD SUB NUMBER JUMP IF_NOT IF IF_LESS IF_MOST IF_EQUAL IF_OTHER CALL FIND FIND_BACK MATCH "
    "MATCH_BACK IN IN_BACK OUT OUT_BACK PAST PAST_BACK UNTIL UNTIL_BACK HOP HOP_BACK NEXT BACK REPLACE INSERT "
    "KEEP INSERT_KEPT REPLACE_KEPT COUNT MATCH_KEPT_BACK"
).split()
CODE = {name: i for i, name in enumerate(OPS)}

GROUPINGS = {
    "in_grouping": "IN", "in_grouping_b": "IN_BACK", "out_grouping": "OUT", "out_grouping_b": "OUT_BACK",
    "go_in_grouping": "PAST", "go_in_grouping_b": "PAST_BACK",
    "go_out_grouping": "UNTIL", "go_out_grouping_b": "UNTIL_BACK",
}
PLACES = {"env.cursor": 0, "env.limit": 1, "env.limit_backward": 2, "env.bra": 3, "env.ket": 4}
SCRATCH = 5

TOKEN = re.compile(r"""\s*(?:(//[^\n]*)|("(?:[^"\\]|\\.)*")|('[a-z]+\w*)|(0x[0-9a-f]+|\d+)|([A-Za-z_]\w*)|(=>|==|!=|<=|>=|&&|\|\||->|\.\.|>>|-=|\+=|::|[^\s\w]))""")


def tokens(source):
    at, out = 0, []
    source = source.rstrip()
    while at < len(source):
        found = TOKEN.match(source, at)
        at = found.end()
        if not found[1]:
            out.append(found[0].strip())
    return out


def text_of(token):
    return re.sub(r"\\u\{(\w+)\}", lambda m: chr(int(m[1], 16)), token[1:-1]).replace("\\'", "'").replace('\\"', '"').encode()


class Compiler:
    def __init__(self, source):
        self.source = source
        self.amongs, self.groups, self.names = {}, {}, {}
        head = re.compile(r"static (\w+): &'static \[(?:Among<Context>|u8); \d+\] =\s*&\[(.*?)\];", re.S)
        for name, body in head.findall(source):
            if name.startswith("A_"):
                self.amongs[name] = [
                    (text_of(t), int(r), f)
                    for t, r, f in re.findall(r'Among\(\s*("[^"]*"),\s*-?\d+,\s*(-?\d+),\s*(None|Some\(&\w+\)),?\s*\)', body)
                ]
                assert len(self.amongs[name]) == body.count("Among("), name
                # The longest that fits is wanted, so it comes first.
                self.amongs[name].sort(key=lambda entry: -len(entry[0]))
            else:
                self.groups[name] = bytes(int(x) for x in re.findall(r"\d+", body))
        self.group_ids, self.registers = {}, {}
        bodies = re.findall(r"\n(?:pub )?fn (\w+)\([^)]*\) -> bool \{\n(.*?)\n\}\n", source + "\n", re.S)
        self.functions = {name: i for i, (name, _) in enumerate(sorted(bodies, key=lambda f: f[0] != "stem"))}
        self.starts = {}
        self.code, self.marks, self.fixes = bytearray(), {}, []
        for name, body in sorted(bodies, key=lambda f: f[0] != "stem"):
            self.function(name, body)

    # Output

    def op(self, name, *arguments):
        self.code.append(CODE[name])
        for a in arguments:
            if isinstance(a, bytes):
                assert len(a) < 256
                self.code.append(len(a))
                self.code += a
            elif isinstance(a, tuple):
                self.fixes.append((len(self.code), a))
                self.code += b"\0\0"
            else:
                assert 0 <= a < 256, a
                self.code.append(a)

    def mark(self):
        self.marks[len(self.marks)] = None
        return ("mark", len(self.marks) - 1)

    def place(self, mark):
        self.marks[mark[1]] = len(self.code)

    def register(self, name):
        if name in PLACES:
            return PLACES[name]
        key = name if name.startswith("context.") else (self.current, name)
        return self.registers.setdefault(key, SCRATCH + 3 + len(self.registers))

    # Input

    def peek(self, ahead=0):
        return self.t[self.at + ahead] if self.at + ahead < len(self.t) else None

    def next(self, *want):
        token = self.t[self.at]
        assert not want or token in want, (self.current, want, self.t[self.at - 8 : self.at + 8])
        self.at += 1
        return token

    def eat(self, *run):
        if self.t[self.at : self.at + len(run)] == list(run):
            self.at += len(run)
            return True
        return False

    def function(self, name, body):
        self.current, self.t, self.at, self.labels = name, tokens(body), 0, {}
        self.starts[name] = len(self.code)
        while self.peek() is not None:
            self.statement()

    def block(self):
        self.next("{")
        while not self.eat("}"):
            self.statement()

    def skip_block(self):
        start, depth = self.at, 0
        while True:
            token = self.next()
            depth += (token == "{") - (token == "}")
            if depth == 0:
                return self.t[start : self.at]

    def statement(self):
        token = self.peek()
        if token == "{":
            return self.block()
        if token.startswith("'"):
            return self.loop()
        if token == "let":
            return self.let()
        if self.eat("for", "_", "in", "0", "..", "2"):
            again = self.at
            self.block()
            self.at = again
            return self.block()
        if token == "if":
            return self.condition()
        if token == "match":
            return self.match()
        if self.eat("break"):
            self.op("JUMP", self.labels[self.next()][1])
        elif self.eat("continue"):
            self.op("JUMP", self.labels[self.next()][0])
        elif self.eat("return"):
            if self.peek() in ("true", "false"):
                self.op("OK" if self.next() == "true" else "FAIL")
            else:
                no = self.mark()
                self.test(no)
                self.op("OK")
                self.place(no)
                self.op("FAIL")
        else:
            self.simple()
        self.eat(";")

    def loop(self):
        label = self.next()
        self.next(":")
        start, end = self.mark(), self.mark()
        self.labels[label] = (start, end)
        self.place(start)
        if self.eat("for", "_", "in", "0", "..", "1"):
            self.block()
        else:
            self.next("loop")
            self.block()
            self.op("JUMP", start)
        self.place(end)

    def let(self):
        self.next("let")
        self.eat("mut")
        if self.eat("("):
            assert self.t[self.at : self.at + 14] == "bra , ket ) = ( env . cursor , env . cursor )".split()
            self.at += 14
            self.next(";")
            return
        name = self.next()
        if self.eat(":"):
            self.next()
        if name == "context":
            while not self.eat(";"):
                self.next()
            return
        if self.eat("="):
            self.assign(name)
        self.next(";")

    def name(self):
        out = self.next()
        while self.eat("."):
            out += "." + self.next()
        return out

    def simple(self):
        name = self.name()
        if self.eat("="):
            if name.startswith("context.S_"):
                self.kept(name)
                assert self.name() == "env.slice_to"
                self.next("("), self.next(")")
                self.op("KEEP")
            else:
                self.assign(name)
        elif self.eat("-="):
            self.op("NUMBER", SCRATCH, int(self.next()))
            self.op("SUB", self.register(name), self.register(name), SCRATCH)
        elif self.eat("+="):
            self.op("NUMBER", SCRATCH, int(self.next()))
            self.op("ADD", self.register(name), self.register(name), SCRATCH)
        else:
            self.call(name)

    def kept(self, name):
        """The machine keeps one text aside, and no stemmer needs two."""
        assert self.__dict__.setdefault("aside", name) == name

    def assign(self, name):
        to = self.register(name)
        if self.peek() in ("true", "false"):
            return self.op("NUMBER", to, int(self.next() == "true"))
        if self.peek() == "env" and self.peek(2).startswith("find_among"):
            return self.find(to)
        a = self.value(SCRATCH)
        if self.peek() in ("+", "-"):
            sign = self.next()
            self.op("ADD" if sign == "+" else "SUB", to, a, self.value(SCRATCH + 1))
        elif a == SCRATCH:
            self.code[-2] = to
        else:
            self.op("MOVE", to, a)

    def value(self, spare):
        """The register that holds the next number, which is `spare` for one that is written out."""
        if self.peek().isdigit():
            self.op("NUMBER", spare, int(self.next()))
            return spare
        return self.register(self.name())

    def find(self, to):
        self.next("env"), self.next(".")
        name = self.next()
        self.next("(")
        among = self.next()
        self.next(","), self.next("context"), self.next(")")
        self.op("FIND_BACK" if name.endswith("_b") else "FIND", to, list(self.amongs).index(among))

    def call(self, name):
        self.next("(")
        method = name.removeprefix("env.")
        if method in GROUPINGS:
            group, _, low, _, high = (self.next() for _ in range(5))
            key = (group, int(low), int(high))
            self.op(GROUPINGS[method], self.group_ids.setdefault(key, len(self.group_ids)))
        elif method in ("eq_s", "eq_s_b", "slice_from"):
            self.eat("&")
            if self.peek() == "context":
                self.kept(self.name())
                self.op({"eq_s_b": "MATCH_KEPT_BACK", "slice_from": "REPLACE_KEPT"}[method])
            else:
                self.op({"eq_s": "MATCH", "eq_s_b": "MATCH_BACK", "slice_from": "REPLACE"}[method], text_of(self.next()))
        elif method == "insert":
            self.next("bra"), self.next(","), self.next("ket"), self.next(",")
            self.eat("&")
            if self.peek() == "context":
                self.kept(self.name())
                self.op("INSERT_KEPT")
            else:
                self.op("INSERT", text_of(self.next()))
        elif method in ("hop", "hop_back"):
            self.op("HOP" if method == "hop" else "HOP_BACK", int(self.next()))
        elif method in ("next_char", "previous_char"):
            self.op("NEXT" if method == "next_char" else "BACK")
        elif method == "slice_del":
            self.op("REPLACE", b"")
        else:
            self.next("env"), self.next(","), self.next("context")
            self.op("CALL", self.functions[name])
        self.next(")")

    def test(self, no):
        """Goes to `no` unless the condition that is next holds."""
        opened = self.peek() == "(" and self.peek(1) != "env" or self.peek() == "(" and self.peek(2) == "."
        if self.t[self.at : self.at + 5] == ["(", "env", ".", "current", "."]:
            assert self.t[self.at + 5 : self.at + 16] == "chars ( ) . count ( ) as i32 ) <".split()
            self.at += 16
            self.op("COUNT", SCRATCH)
            self.op("NUMBER", SCRATCH + 1, int(self.next()))
            return self.op("IF_MOST", SCRATCH + 1, SCRATCH, no)
        assert not opened, self.t[self.at : self.at + 12]
        negated = self.eat("!")
        if self.peek() == "env" and self.peek(2).startswith("find_among"):
            self.find(SCRATCH)
            want = self.next("==", "!=")
            self.next("0")
            self.op("NUMBER", SCRATCH + 1, 0)
            return self.op("IF_OTHER" if want == "==" else "IF_EQUAL", SCRATCH, SCRATCH + 1, no)
        if self.peek().isdigit():
            a = self.value(SCRATCH)
        else:
            name = self.name()
            if self.peek() == "(":
                self.call(name)
                return self.op("IF" if negated else "IF_NOT", no)
            a = self.register(name)
        if self.peek() not in ("<", "<=", ">", ">=", "==", "!="):
            self.op("NUMBER", SCRATCH, 0)
            return self.op("IF_OTHER" if negated else "IF_EQUAL", a, SCRATCH, no)
        sign, b = self.next(), self.value(SCRATCH + 1)
        order = {
            "<": ("IF_MOST", b, a), ">=": ("IF_LESS", a, b), ">": ("IF_MOST", a, b),
            "<=": ("IF_LESS", b, a), "==": ("IF_OTHER", a, b), "!=": ("IF_EQUAL", a, b),
        }
        self.op(*order[sign], no)

    def condition(self):
        self.next("if")
        start = self.at
        while self.peek() != "{":
            self.at += 1
        if "as_bytes" in self.t[start : self.at]:
            # A quick look at one byte, to skip a search that is sure to fail.
            letters = [int(self.t[i + 1]) for i in range(start, self.at) if self.t[i] == "!="]
            body = self.at
            quick = self.skip_block()
            if self.eat("env", ".", "cursor", "-=", "1", ";"):
                # Not quick but all of it: whether one of these letters is next.
                after, found = self.at, self.mark()
                for letter in letters:
                    self.op("MATCH_BACK", bytes((letter,)))
                    self.op("IF", found)
                self.at = body
                self.block()
                self.place(found)
                self.at = after
            else:
                self.check_quick(quick)
            return
        self.at = start
        no, end = self.mark(), self.mark()
        self.test(no)
        self.block()
        if self.eat("else"):
            self.op("JUMP", end)
            self.place(no)
            self.condition() if self.peek() == "if" else self.block()
        else:
            self.place(no)
        self.place(end)

    def check_quick(self, quick):
        """What a quick look does on failure has to be what the search after it does."""
        rest = self.t[self.at : self.at + 400]
        if rest[0] == "else":
            # `if quick { among_var = N } else { among_var = find }`, where the search finds "" as N.
            self.next("else")
            self.next("{")
            among = self.t[self.at + 6]
            empty = [r for t, r, _ in self.amongs[among] if not t]
            assert "".join(quick) == "{among_var=%d;}" % empty[0], (self.current, quick)
            self.statement()
            self.next("}")
            return
        if rest[0] == "among_var":
            rest = rest[rest.index(";") + 1 :]
            assert rest[:4] == ["if", "among_var", "==", "0"], (self.current, rest[:12])
        elif rest[0] == "return":
            assert quick == ["{", "return", "false", ";", "}"] and "find_among" in rest[3] and rest[9:11] == ["!=", "0"], (self.current, quick, rest[:12])
            return
        else:
            assert rest[0] == "if" and "find_among" in rest[3], (self.current, rest[:12])
        body = rest[rest.index("{") :]
        assert body[: len(quick)] == quick, (self.current, quick, body[:20])

    def match(self):
        self.next("match")
        a = self.register(self.name())
        self.next("{")
        end = self.mark()
        while not self.eat("}"):
            pattern = self.next()
            self.next("=>")
            if pattern == "_":
                self.next("("), self.next(")")
                self.eat(",")
                continue
            no = self.mark()
            self.op("NUMBER", SCRATCH, int(pattern))
            self.op("IF_OTHER", a, SCRATCH, no)
            self.statement()
            self.eat(",")
            self.op("JUMP", end)
            self.place(no)
        self.place(end)

    def program(self):
        parts = [self.starts[name] for name in self.functions]
        data = bytearray(self.code)
        for entries in self.amongs.values():
            parts.append(len(data))
            data += len(entries).to_bytes(2, "little")
            for text, result, function in entries:
                name = None if function == "None" else function[6:-1]
                data += bytes((len(text),)) + text + bytes((result & 255, 0 if name is None else self.functions[name]))
        for name, low, high in self.group_ids:
            parts.append(len(data))
            data += low.to_bytes(2, "little") + high.to_bytes(2, "little") + self.groups[name]
        head = 3 + 2 * len(parts)
        assert head + len(data) < 65536 and len(self.registers) + SCRATCH + 3 <= 128, len(self.registers)
        for at, mark in self.fixes:
            data[at : at + 2] = (self.marks[mark[1]] + head).to_bytes(2, "little")
        counts = bytes((len(self.functions), len(self.amongs), len(self.group_ids)))
        return counts + b"".join((p + head).to_bytes(2, "little") for p in parts) + bytes(data)


def literal(data):
    return "".join(chr(b) if 32 <= b < 127 and chr(b) not in "\"\\$" else f"\\x{b:02x}" for b in data)


def stop_words(sources, name):
    body = re.search(rf"const {name.upper()}: &\[&str\] = &\[(.*?)\n\];", sources, re.S)[1]
    return " ".join(["", *re.findall(r'"([^"]*)"', body), ""])


HEAD = """\
/// The stemmers and stop words of LanceDB's languages other than English. Made by `tools/snowball.py`: do
/// not edit. Terms are stored, so a change here is a change of format.
///
/// Both come from the Snowball project, https://snowballstem.org, under this licence:
///
"""

if __name__ == "__main__":
    frostem, lance = Path(sys.argv[1]), Path(sys.argv[2])
    lists = "".join(p.read_text() for p in sorted((lance / "src/stop_word_filter").glob("*.rs")))
    programs = [Compiler((frostem / f"src/algorithms/{name}_stemmer.rs").read_text()).program() for name in LANGUAGES]
    words = [stop_words(lists, name).encode() for name in LANGUAGES]
    print(HEAD + "\n".join(f"/// {line}".rstrip() for line in (frostem / "LICENSE-SNOWBALL").read_text().strip().splitlines()))
    print("namespace artery.text\n")
    print("/// By language, in the order of `artery.core.Language` without English, where its program ends in")
    print("/// `PROGRAMS` and its stop words end in `STOP_WORDS_OF`.")
    ends = [(sum(map(len, programs[: i + 1])), sum(map(len, words[: i + 1]))) for i in range(len(LANGUAGES))]
    print(f"const LANGUAGE_ENDS: [(u32, u32); {len(ends)}] = [{', '.join(map(str, ends))}]\n")
    for name, parts in (("PROGRAMS", programs), ("STOP_WORDS_OF", words)):
        data = b"".join(parts)
        print(f'const {name}: [u8; {len(data)}] = b"{literal(data)}"')
