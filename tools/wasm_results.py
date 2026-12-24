"""Makes functions that call functions that can fail smaller. Part of `wasm-cc`, which see.

A function that can fail writes a tag, 0 or 1, and then its value or its error where its caller says. Blood
gives every call its own place for that, and every call its own copy of the way out: copy the error to
where this function's own result goes, mark it as an error, free what is held, return. clang shares none
of it, because it differs in the place.

- `in_place` lets callees write straight to where this function's own result goes, when nothing is there
  yet. The error is then in place already.
- `share_places` uses one place for calls whose results are never wanted at the same time.
- `fold_blocks` keeps one of each set of blocks that are now the same.

Whatever these do not recognize they leave alone.
"""
import re

VALUE = r'%(?:"[^"]+"|[\w$.]+)'
NAME = re.compile(VALUE)
LABEL = re.compile(r'("[^"]+"|[\w$.]+):')
DEFINED = re.compile(rf"  ({VALUE}) = ")
TARGET = re.compile(rf"label ({VALUE})")
FUNCTION = re.compile(r"^define .*?^}$", re.S | re.M)

# A place for a result, and the kinds of result: the tag, then words.
PLACE = re.compile(rf"  ({VALUE}) = alloca (%E_R_t_\w+), align 8$")
KIND = re.compile(r"^(%E_R_t_\w+) = type \{ i8, \[(\d+) x i64\] \}$", re.M)
# An address a fixed way into something.
INSIDE = re.compile(rf"  ({VALUE}) = getelementptr inbounds i8, ptr ({VALUE}), i(?:32|64) (\d+)$")
# A call that writes its result to a place and forgets the address. Whatever it leaves unwritten nobody
# may read.
FILLS = re.compile(rf"call [^(]*\(ptr [^%]*sret\((?:[^()]|\([^()]*\))*\) align 8 ({VALUE})[,)]")
OWN = re.compile(rf"\(ptr [^%]*sret\((%E_R_t_\w+)\) align 8 dereferenceable\(\d+\) ({VALUE})[,)]")
# The way out with an error, and the test that leads there and nowhere else: the tag is not 0.
COPY = re.compile(
    rf"  call void @llvm\.memcpy\.p0\.p0\.i64\(ptr [^%]*({VALUE}), ptr [^%]*({VALUE}), i64 (\d+), i1 false\)$")
MARK = re.compile(rf"  store i8 1, ptr ({VALUE}), align \d+$")
TAG = re.compile(rf"  ({VALUE}) = load i8, ptr ({VALUE}), align \d+, !range !\{{i8 0, i8 2\}}")
TEST = re.compile(rf"  switch i8 ({VALUE}), label ({VALUE}) \[\n    i8 0, label ({VALUE})\n  \]")

# A function's code: each block's label, with its %, and its instructions.
Blocks = list[tuple[str, list[str]]]


def split(lines: list[str]) -> Blocks:
    blocks, table = [], False
    for line in lines:
        if table:
            blocks[-1][1][-1] += "\n" + line
            table = not line.startswith("  ]")
        elif label := LABEL.match(line):
            blocks.append(("%" + label[1], []))
        elif line.strip():
            blocks[-1][1].append(line)
            table = line.endswith("[")
    return blocks


def ways_on(blocks: Blocks) -> list[list[int]]:
    """The blocks that each block leads to."""
    at = {label: i for i, (label, _) in enumerate(blocks)}
    return [[at[to] for to in TARGET.findall(code[-1])] for _, code in blocks]


def places_of(blocks: Blocks) -> dict[str, str]:
    """The places for results in this function, with their kinds."""
    return {m[1]: m[2] for line in blocks[0][1] if (m := PLACE.match(line))}


def addresses(blocks: Blocks, places) -> dict[str, tuple[str, int]]:
    """Every name for an address in one of `places`, with the place and how far in."""
    known = {place: (place, 0) for place in places}
    steps = [m for _, code in blocks for line in code if (m := INSIDE.match(line))]
    more = True
    while more:
        more = False
        for name, base, skip in (m.groups() for m in steps):
            if base in known and name not in known:
                place, at = known[base]
                known[name] = (place, at + int(skip))
                more = True
    return known


def touched(blocks: Blocks, known: dict[str, tuple[str, int]]) -> tuple[list[list[tuple[set, set]]], set[str]]:
    """For each block, in order, the places each instruction uses and those it fills, and the places whose
    address goes somewhere it can't be followed."""
    steps, lost = [], set()
    for _, code in blocks:
        steps.append([])
        for line in code:
            names = [name for name in NAME.findall(line) if name in known]
            if not names or INSIDE.match(line) or PLACE.match(line):
                continue
            used, filled = {known[name][0] for name in names}, set()
            what = line.split(" = ", 1)[-1].strip()
            if what.startswith("store "):
                lost |= {known[name][0] for name in NAME.findall(line.split(", ptr ", 1)[0]) if name in known}
            elif (call := FILLS.search(line)) and names == [call[1]]:
                # Part of a place counts as used, since the rest of it keeps what it had.
                if known[call[1]][1] == 0:
                    used, filled = set(), used
            elif not what.startswith("load ") and "@llvm.memcpy." not in what and "@llvm.memset." not in what:
                lost |= used
            steps[-1].append((used, filled))
    return steps, lost


def wanted_after(blocks: Blocks, steps, ends=None) -> list[set[str]]:
    """The places whose contents each block's successors still use. `ends` adds what a block uses last."""
    ends = ends or {}
    on = ways_on(blocks)
    before = [set() for _ in blocks]
    after = [set() for _ in blocks]
    more = True
    while more:
        more = False
        for i in reversed(range(len(blocks))):
            after[i] = set().union(ends.get(i, ()), *(before[to] for to in on[i]))
            now = set(after[i])
            for used, filled in reversed(steps[i]):
                now = now - filled | used
            if now != before[i]:
                before[i] = now
                more = True
    return after


def rename(blocks: Blocks, to: dict[str, str]) -> Blocks:
    """Uses other places for those in `to`."""
    return [
        (label, [
            NAME.sub(lambda m: to.get(m[0], m[0]), line)
            for line in code if not ((m := PLACE.match(line)) and m[1] in to)
        ])
        for label, code in blocks
    ]


def share_places(blocks: Blocks, words: dict[str, int]) -> Blocks:
    places = {place: kind for place, kind in places_of(blocks).items() if kind in words}
    steps, lost = touched(blocks, addresses(blocks, places))
    clash = {place: set() for place in places if place not in lost}
    if len(clash) < 2:
        return blocks
    for after, block in zip(wanted_after(blocks, steps), steps):
        now = set(after)
        for used, filled in reversed(block):
            for place in (used | filled) & clash.keys():
                clash[place] |= now | used
            now = now - filled | used
    to, groups = {}, []
    for place, others in clash.items():
        for group in groups:
            if words[places[place]] == words[places[group[0]]] and not any(
                other in others or place in clash[other] for other in group
            ):
                group.append(place)
                to[place] = group[0]
                break
        else:
            groups.append([place])
    return rename(blocks, to) if to else blocks


def error_exits(blocks: Blocks, own: str, places: dict[str, str], words: dict[str, int], known) -> dict[int, str]:
    """The blocks that only pass on the error in a place, with that place."""
    leads = [[] for _ in blocks]
    for i, on in enumerate(ways_on(blocks)):
        for to in on:
            leads[to].append(i)

    def tested(i: int, place: str) -> bool:
        code = blocks[i][1]
        test = TEST.match(code[-1])
        tag = TAG.match(code[-2]) if len(code) > 1 else None
        return bool(test and tag and test[1] == tag[1] and test[2] != test[3] and known.get(tag[2]) == (place, 0))

    exits = {}
    for i, (label, code) in enumerate(blocks):
        code = [line for line in code if not INSIDE.match(line)]
        if len(code) != 3 or code[2] != "  ret void":
            continue
        copy, mark = COPY.match(code[0]), MARK.match(code[1])
        if not copy or not mark or known.get(copy[1]) != (own, 8) or known.get(mark[1]) != (own, 0):
            continue
        place, skip = known.get(copy[2], (own, 0))
        if place not in places or skip != 8 or int(copy[3]) > 8 * words[places[place]]:
            continue
        if leads[i] and all(tested(j, place) and TEST.match(blocks[j][1][-1])[2] == label for j in leads[i]):
            exits[i] = place
    return exits


def in_place(head: str, blocks: Blocks, words: dict[str, int]) -> Blocks:
    result = OWN.search(head)
    if not result or result[1] not in words:
        return blocks
    own = result[2]
    places = {place: kind for place, kind in places_of(blocks).items() if words.get(kind, 1 << 30) <= words[result[1]]}
    known = addresses(blocks, [own, *places])
    exits = error_exits(blocks, own, places, words, known)
    if not exits:
        return blocks
    steps, lost = touched(blocks, known)
    for i in exits:
        steps[i] = []

    # Where something may have been written to this function's own result. Its address may have gone
    # anywhere from there on, which is why nothing is written in place after that.
    on = ways_on(blocks)
    begun, todo = [False] * len(blocks), list(range(len(blocks)))
    while todo:
        i = todo.pop()
        if begun[i] or any(own in used | filled for used, filled in steps[i]):
            for to in on[i]:
                if not begun[to]:
                    begun[to] = True
                    todo.append(to)

    after = wanted_after(blocks, steps, {i: {place} for i, place in exits.items()})

    def free(place: str) -> bool:
        """Whether `place` is never filled or wanted once this function's own result has been begun."""
        for i, block in enumerate(steps):
            begins = begun[i]
            if begins and exits.get(i) == place:
                return False
            for j, (used, filled) in enumerate(block):
                begins = begins or own in used | filled
                if begins and place in used | filled:
                    return False
            if begins and place in after[i]:
                return False
        return True

    count = {place: list(exits.values()).count(place) for place in exits.values()}
    for place in sorted(count.keys() - lost, key=lambda place: (-count[place], place)):
        if free(place):
            blocks = [(label, ["  ret void"] if exits.get(i) == place else code)
                      for i, (label, code) in enumerate(blocks)]
            return rename(blocks, {place: own})
    return blocks


def fold_blocks(blocks: Blocks) -> Blocks:
    # Names that the first block gives to addresses hold everywhere.
    fixed = {}

    def resolve(line: str, names: dict[str, tuple[str, int]]) -> bool:
        """Notes what address `line` gives a name to, if that is what it does."""
        if not (step := INSIDE.match(line)):
            return False
        base, at = names.get(step[2], (step[2], 0))
        names[step[1]] = (base, at + int(step[3]))
        return True

    for line in blocks[0][1]:
        resolve(line, fixed)

    def meaning(code: list[str]) -> str:
        """The block without the names it chose."""
        names, lines = dict(fixed), []
        for line in code:
            if resolve(line, names):
                continue
            if new := DEFINED.match(line):
                names[new[1]] = (f"<{len(lines)}>", 0)
            lines.append(NAME.sub(lambda m: "{}+{}".format(*names.get(m[0], (m[0], 0))), line))
        return "\n".join(lines)

    while True:
        users = {}
        for i, (_, code) in enumerate(blocks):
            for name in NAME.findall("\n".join(code)):
                users.setdefault(name, set()).add(i)
        # A block that chooses a value by where it was reached from tells blocks apart that are the same.
        choosy = {label for label, code in blocks if " = phi " in code[0]}
        first, to = {}, {}
        for i, (label, code) in enumerate(blocks):
            if i == 0 or label in choosy or choosy.intersection(TARGET.findall(code[-1])):
                continue
            if any((new := DEFINED.match(line)) and users[new[1]] != {i} for line in code):
                continue
            kept = first.setdefault(meaning(code), label)
            if kept != label:
                to[label] = kept
        if not to:
            return blocks
        blocks = [
            (label, [*code[:-1], TARGET.sub(lambda m: "label " + to.get(m[1], m[1]), code[-1])])
            for label, code in blocks if label not in to
        ]


def share_results(ir: str) -> str:
    """The whole of it, for one part of the program."""
    words = {kind: int(count) for kind, count in KIND.findall(ir)}

    def function(m: re.Match) -> str:
        head, *lines, end = m[0].split("\n")
        if not LABEL.match(lines[0]):
            return m[0]
        blocks = fold_blocks(in_place(head, share_places(split(lines), words), words))
        return "\n".join([head, *(line for label, code in blocks for line in (label[1:] + ":", *code)), end])

    return FUNCTION.sub(function, ir)
