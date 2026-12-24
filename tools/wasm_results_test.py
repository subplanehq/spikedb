"""Tests of `wasm_results`: programs do the same before and after, and get the places and blocks they should."""
import random
import re
import shutil
import subprocess

import pytest

import wasm_results

TYPES = "%E_R_t_a = type { i8, [3 x i64] }\n%E_R_t_b = type { i8, [2 x i64] }\n%E_R_t_big = type { i8, [5 x i64] }\n"
CALLEES = {
    kind: f"declare fastcc void @call_{kind}(ptr sret(%E_R_t_{kind}) align 8, i64)" for kind in ("a", "b", "big")
}


def call(place: str, kind: str, n: int, ok: str, bad: str) -> list[str]:
    """What Blood writes for a call that can fail."""
    return [
        f"  call fastcc void @call_{kind}(ptr sret(%E_R_t_{kind}) align 8 {place}, i64 {n})",
        f"  %tag{n} = load i8, ptr {place}, align 1, !range !{{i8 0, i8 2}}, !noundef !{{}}",
        f"  switch i8 %tag{n}, label %{bad} [",
        f"    i8 0, label %{ok}",
        "  ]",
    ]


def way_out(place: str, n: int, size: int) -> list[str]:
    return [
        f"  %from{n} = getelementptr inbounds i8, ptr {place}, i32 8",
        f"  call void @llvm.memcpy.p0.p0.i64(ptr nonnull align 8 %own8, ptr nonnull align 8 %from{n}, i64 {size}, i1 false)",
        "  store i8 1, ptr %__sret, align 1",
        "  ret void",
    ]


def function(name: str, places: dict[str, str], body: list[str]) -> str:
    return "\n".join([
        f"define hidden fastcc void @{name}(ptr noalias sret(%E_R_t_a) align 8 dereferenceable(32) %__sret) #0 {{",
        "entry:",
        *(f"  {place} = alloca %E_R_t_{kind}, align 8" for place, kind in places.items()),
        "  %own8 = getelementptr inbounds i8, ptr %__sret, i32 8",
        *body,
        "}",
    ])


def two_calls(first: str, second: str, between: list[str] = ()) -> str:
    return TYPES + function("f", {"%p1": first, "%p2": second}, [
        *call("%p1", first, 1, "ok1", "bad1"),
        "bad1:", *way_out("%p1", 1, 16),
        "ok1:", *between,
        *call("%p2", second, 2, "ok2", "bad2"),
        "bad2:", *way_out("%p2", 2, 16),
        "ok2:", "  store i8 0, ptr %__sret, align 1", "  ret void",
    ])


def test_errors_are_written_where_they_go():
    out = wasm_results.share_results(two_calls("a", "a"))
    assert "alloca" not in out and "memcpy" not in out
    assert out.count("sret(%E_R_t_a) align 8 %__sret") == 2
    assert out.count("  ret void") == 2


def test_a_result_too_large_for_the_function_keeps_its_place():
    out = wasm_results.share_results(two_calls("big", "big"))
    assert out.count("alloca") == 1 and out.count("memcpy") == 1


def test_a_place_still_wanted_is_not_shared():
    keep = ["  %x = getelementptr inbounds i8, ptr %p1, i32 8"]
    ir = two_calls("big", "big", keep).replace("ok2:\n", "ok2:\n  %v = load i64, ptr %x, align 8\n  store i64 %v, ptr %own8, align 8\n")
    assert wasm_results.share_results(ir).count("alloca") == 2


def test_an_address_that_gets_away_is_left_alone():
    ir = two_calls("a", "a", ["  call void @look(ptr %p1)"]) + "\ndeclare void @look(ptr)\n"
    out = wasm_results.share_results(ir)
    assert "%p1 = alloca" in out and "@look(ptr %p1)" in out


def test_a_begun_result_is_not_overwritten():
    out = wasm_results.share_results(two_calls("a", "a", ["  store i64 5, ptr %own8, align 8"]))
    assert out.count("alloca") == 1 and "sret(%E_R_t_a) align 8 %__sret, i64" not in out


def test_an_error_may_be_made_in_the_result_itself():
    ir = two_calls("a", "a", [
        "  br i1 undef, label %go, label %made",
        "made:",
        "  call fastcc void @beyond(ptr sret([3 x i64]) align 8 %own8, i32 1)",
        "  store i8 1, ptr %__sret, align 1",
        "  ret void",
        "go:",
    ])
    assert "alloca" not in wasm_results.share_results(ir)


def test_nothing_is_written_in_place_once_the_address_of_the_result_is_known():
    out = wasm_results.share_results(two_calls("a", "a", ["  call void @look(ptr %own8)"]))
    assert out.count("alloca") == 1 and "sret(%E_R_t_a) align 8 %__sret, i64" not in out


def test_an_exit_whose_tag_was_not_tested_is_kept():
    ir = two_calls("a", "a").replace("switch i8 %tag1", "switch i8 %other1").replace(
        "  %tag1 = ", "  %other1 = load i8, ptr %own8, align 1\n  %tag1 = ")
    out = wasm_results.share_results(ir)
    assert "store i8 1, ptr %__sret" in out


def test_blocks_reached_by_a_choice_stay_apart():
    ir = """define i64 @f(i1 %c) {
entry:
  br i1 %c, label %a, label %b
a:
  br label %end
b:
  br label %end
end:
  %x = phi i64 [ 1, %a ], [ 2, %b ]
  ret i64 %x
}"""
    assert wasm_results.share_results(ir) == ir


def test_blocks_that_differ_only_in_names_become_one():
    ir = """define void @f(i1 %c, ptr %p) {
entry:
  %q = getelementptr inbounds i8, ptr %p, i32 8
  br i1 %c, label %a, label %b
a:
  %x = load i64, ptr %q, align 8
  store i64 %x, ptr %p, align 8
  ret void
b:
  %r = getelementptr inbounds i8, ptr %p, i32 8
  %y = load i64, ptr %r, align 8
  store i64 %y, ptr %p, align 8
  ret void
}"""
    assert wasm_results.share_results(ir).count("load i64") == 1
    assert wasm_results.share_results(ir.replace("ptr %p, i32 8\n  %y", "ptr %p, i32 16\n  %y")).count("load i64") == 2


def test_blocks_whose_values_are_used_later_stay_apart():
    ir = """define i64 @f(i1 %c, ptr %p) {
entry:
  br i1 %c, label %a, label %b
a:
  %x = load i64, ptr %p, align 8
  br label %a2
b:
  %y = load i64, ptr %p, align 8
  br label %a2
a2:
  ret i64 0
c:
  %z = add i64 %x, %y
  ret i64 %z
}"""
    assert wasm_results.share_results(ir).count("load i64") == 2
    alone = ir.replace("c:\n  %z = add i64 %x, %y\n  ret i64 %z\n", "")
    assert wasm_results.share_results(alone).count("load i64") == 1


def random_program(pick: random.Random, number: int) -> str:
    """Calls that can fail in a random order, with loops, results used later and results begun early."""
    count = pick.randint(2, 7)
    kinds = [pick.choice(["a", "a", "b", "big"]) for _ in range(count)]
    size = {"a": 3, "b": 2, "big": 5}
    places = {f"%p{i}": kind for i, kind in enumerate(kinds)}
    body = ["  %sum = alloca i64, align 8", "  store i64 0, ptr %sum, align 8",
            "  %turns = alloca i64, align 8", "  store i64 0, ptr %turns, align 8", "  br label %b0"]
    name = 0

    def add(address: str, at: int) -> list[str]:
        nonlocal name
        name += 1
        return [
            f"  %at{name} = getelementptr inbounds i8, ptr {address}, i32 {at}",
            f"  %v{name} = load i64, ptr %at{name}, align 8",
            f"  %s{name} = load i64, ptr %sum, align 8",
            f"  %m{name} = mul i64 %s{name}, 31",
            f"  %t{name} = add i64 %m{name}, %v{name}",
            f"  store i64 %t{name}, ptr %sum, align 8",
        ]

    for i, kind in enumerate(kinds):
        body += [f"b{i}:"]
        if pick.random() < 0.15:
            body += [f"  store i64 {pick.randint(1, 99)}, ptr %own8, align 8"]
        if pick.random() < 0.1:
            body += ["  call void @begin(ptr %own8)"]
        body += call(f"%p{i}", kind, i, f"ok{i}", f"bad{i}")
        body += [f"bad{i}:"]
        if pick.random() < 0.2:
            body += add(f"%p{i}", 8) + ["  %f{0} = load i64, ptr %sum, align 8".format(f"x{i}"),
                                       f"  store i64 %fx{i}, ptr %own8, align 8",
                                       "  store i8 1, ptr %__sret, align 1", "  ret void"]
        elif pick.random() < 0.2:
            body += [f"  br label %ok{i}"]
        else:
            body += way_out(f"%p{i}", i, 8 * min(size[kind], 3))
        body += [f"ok{i}:"]
        # Every place up to here has been filled on every way here.
        for j in pick.sample(range(i + 1), pick.randint(0, min(2, i + 1))):
            body += add(f"%p{j}", 8 * pick.randint(1, size[kinds[j]]))
        on = f"b{i + 1}" if i + 1 < count else "end"
        if pick.random() < 0.3:
            body += [f"  %n{i} = load i64, ptr %turns, align 8", f"  %n{i}.1 = add i64 %n{i}, 1",
                     f"  store i64 %n{i}.1, ptr %turns, align 8", f"  %again{i} = icmp slt i64 %n{i}, 2",
                     f"  br i1 %again{i}, label %b{pick.randint(0, i)}, label %{on}"]
        else:
            body += [f"  br label %{on}"]
    body += ["end:", "  %last = load i64, ptr %sum, align 8", "  store i64 %last, ptr %own8, align 8",
             "  store i8 0, ptr %__sret, align 1", "  ret void"]
    return function(f"f{number}", places, body)


# Fills results by a sequence of its own, so that how often each call ran and in what order shows. A
# result's unwritten words are not looked at: `kept` says how many of them an error or a value has.
DRIVER = """
#include <stdint.h>
#include <stdio.h>
typedef struct { uint8_t tag; uint64_t word[5]; } Result;
extern void (*const programs[])(Result *);
extern const int count;
static uint64_t state, trace;
static void fill(Result *to, uint64_t n, int words) {
    state = state * 6364136223846793005u + 1442695040888963407u;
    trace = trace * 31 + n;
    for (int i = 0; i < words; i++) to->word[i] = state >> 7 ^ (n + i);
    to->tag = (state >> 40) % 5 == 0;
}
void begin(uint64_t *to) { *to = trace; }
void fill_a(Result *to, uint64_t n) { fill(to, n, 3); }
void fill_b(Result *to, uint64_t n) { fill(to, n, 2); }
void fill_big(Result *to, uint64_t n) { fill(to, n, 5); }
int main(void) {
    for (int p = 0; p < count; p++) {
        uint64_t all = 0;
        for (int seed = 0; seed < 200; seed++) {
            Result own = {0};
            state = seed * 7919 + p;
            trace = 0;
            programs[p](&own);
            all = all * 1000003 + own.word[0] * 7 + own.tag + trace * 13;
        }
        printf("%d %llx\\n", p, (unsigned long long)all);
    }
}
"""


@pytest.mark.skipif(not shutil.which("clang"), reason="needs clang")
def test_random_programs_do_the_same(tmp_path):
    count = 400
    pick = random.Random(1)
    ir = TYPES + "\n".join(random_program(pick, i) for i in range(count)) + "\n"
    rest = "declare void @begin(ptr)\ndeclare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)\nattributes #0 = { nounwind }\n"
    for kind in CALLEES:
        rest += f"declare void @fill_{kind}(ptr, i64)\n"
        rest += (f"define internal fastcc void @call_{kind}(ptr sret(%E_R_t_{kind}) align 8 %to, i64 %n) noinline {{\n"
                 f"  call void @fill_{kind}(ptr %to, i64 %n)\n  ret void\n}}\n")
    for i in range(count):
        rest += (f"define internal void @run{i}(ptr %to) {{\n"
                 f"  call fastcc void @f{i}(ptr sret(%E_R_t_a) align 8 %to)\n  ret void\n}}\n")
    rest += f"@count = constant i32 {count}\n@programs = constant [{count} x ptr] ["
    rest += ", ".join(f"ptr @run{i}" for i in range(count)) + "]\n"
    small = wasm_results.share_results(ir)
    assert small.count(" alloca ") < ir.count(" alloca ") * 0.8
    assert len(re.findall(r"sret\(%E_R_t_\w+\) align 8 %__sret, i64", small)) > count / 10

    (tmp_path / "driver.c").write_text(DRIVER)
    printed = []
    for name, text in ("before", ir), ("after", small):
        (tmp_path / f"{name}.ll").write_text(text + rest)
        subprocess.run(["clang", "-O1", "-w", "-o", tmp_path / name, tmp_path / f"{name}.ll", tmp_path / "driver.c"], check=True)
        printed.append(subprocess.run([tmp_path / name], check=True, capture_output=True, text=True).stdout.split("\n"))
    assert len(printed[0]) == count + 1
    assert [a for a, b in zip(*printed) if a != b] == []
