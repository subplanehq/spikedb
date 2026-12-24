// Splits the engine in two: a core, which is loaded at the start, and extras, which are loaded when a
// call first needs them. The extras are whatever only the functions in DOORS use. In the core each door
// is a jump through a place in the function table that the extras fill in when they are loaded.
import { createHash } from "node:crypto";

/**
 * The functions that begin the extras. Every way to one must first pass `artery.core.need_extras`,
 * since without the extras calling it stops the engine. Each has to be `@inline(never)`.
 */
const DOORS = [
  "artery.capi.Json.words_object",
  "artery.capi.build_lists",
  "artery.capi.change_columns",
  "artery.capi.count_arrays",
  "artery.capi.put_arrays",
  "artery.capi.put_cell",
  "artery.capi.read_array",
  "artery.capi.read_columns",
  "artery.capi.read_index_options",
  "artery.capi.read_merge_options",
  "artery.capi.read_rare_type",
  "artery.capi.read_update_options",
  "artery.engine.Table.merge_locked",
  "artery.engine.Table.update",
  "artery.engine.TextSearch.combine",
  "artery.engine.TextSearch.rare_terms_of",
  "artery.engine.add_rare_fields",
  "artery.engine.logged_as",
  "artery.engine.plan_computed",
  "artery.engine.rebuild",
  "artery.engine.work_out",
  "artery.filter.Parser.is_same",
  "artery.filter.Parser.made",
  "artery.filter.Parser.worked_out",
  "artery.filter.narrow_test",
  "artery.filter.result_of",
  "artery.filter.times_in_step",
  "artery.storage.replace_table",
  "artery.text.Index.matches",
  "artery.text.group_places",
  "artery.text.push_places",
];

const NAME = String.raw`\$(?:"[^"]*"|[^\s()]+)`;
const all = (text, pattern) => [...text.matchAll(new RegExp(pattern, "gm"))].map((match) => match[1]);

/** The name in the source of what Blood compiled to `symbol`, without its hash. */
function plain(symbol) {
  return symbol.replace(/^\$"?blood\$[\w.]*?_(?=artery\.)/, "").replace(/"?$/, "").replace(/\$[0-9a-f]{32}$/, "").replace(/_[0-9a-f]{16,}$/, "");
}

/** Splits `text`, a module as `wasm-dis` writes it with the names of its functions. */
export function split(text) {
  const parts = text.split(/\n(?= \()/);
  parts[0] = "(module";
  parts[parts.length - 1] = parts.at(-1).replace(/\n\)\s*$/, "");
  const kinds = Map.groupBy(parts.slice(1), (part) => /^ \((\w+)/.exec(part)[1]);
  const kind = (name) => kinds.get(name) ?? [];
  const functions = new Map(kind("func").map((part) => [new RegExp(`^ \\(func (${NAME})`).exec(part)[1], part]));
  const imports = new Map(kind("import").map((part) => [new RegExp(`\\((?:func|global|memory|table) (${NAME})`).exec(part)[1], part]));

  const doors = DOORS.map((door) => {
    const found = [...functions.keys()].filter((name) => plain(name) === door);
    if (found.length !== 1) throw new Error(`${found.length} functions are called ${door}; is it still used, and @inline(never)?`);
    return found[0];
  });
  // What the core needs: everything reached from outside or through the table without opening a door.
  const calls = (name) => all(functions.get(name), `\\((?:call|return_call|ref\\.func) (${NAME})`);
  const core = new Set(doors);
  const next = [...kind("export"), ...kind("elem"), ...kind("start")].flatMap((part) => all(part, `(${NAME})`));
  while (next.length > 0) {
    const name = next.pop();
    if (core.has(name) || !functions.has(name)) continue;
    core.add(name);
    next.push(...calls(name));
  }
  doors.forEach((door) => core.delete(door));
  const extras = [...functions.keys()].filter((name) => !core.has(name));

  const [, table, size] = new RegExp(`\\(table (${NAME}) (\\d+) \\d+ funcref\\)`).exec(kind("table")[0]);
  const wide = Number(size) + doors.length;
  const stub = (door, i) => {
    const params = all(functions.get(door).split("\n")[0], "\\(param \\S+ (\\w+)\\)");
    const [result = ""] = all(functions.get(door).split("\n")[0], "(\\(result \\w+\\))");
    const signature = `${params.map((type) => `(param ${type})`).join(" ")} ${result}`;
    const passed = params.map((_, at) => `(local.get ${at})`).join(" ");
    return ` (func ${door} ${signature}\n  (call_indirect ${table} ${signature} ${passed} (i32.const ${Number(size) + i})))`;
  };

  // What the extras take from the core, by a short name. What the core imports, they import as well.
  const used = new Set(extras.flatMap(calls));
  const taken = [...used].filter((name) => core.has(name));
  const shared = extras.flatMap((name) => all(functions.get(name), `\\(global\\.[gs]et (${NAME})`));
  const globals = kind("global").filter((part) => shared.includes(new RegExp(`global (${NAME})`).exec(part)[1]));
  const given = [], asked = [];
  const give = (what, name, type, as = `x${given.length.toString(36)}`) => {
    given.push(` (export "${as}" (${what} ${name}))`);
    asked.push(` (import "core" "${as}" (${what} ${name} ${type}))`);
  };
  for (const name of taken) {
    const head = functions.get(name).split("\n")[0];
    give("func", name, all(head, "(\\((?:param|result) [^)]*\\))").join(" "));
  }
  for (const part of globals) {
    const [, name, type] = new RegExp(`global (${NAME}) (\\(mut \\w+\\)|\\w+)`).exec(part);
    give("global", name, type);
  }
  give("table", table, `${wide} ${wide} funcref`);
  const memory = kind("memory")[0].trim().slice("(memory ".length, -1).split(" ");
  // The two share addresses and names of no meaning, so files of different builds must not load together.
  const build = createHash("sha256").update(text).update(doors.join()).digest("hex").slice(0, 12);
  give("memory", memory[0], memory.slice(1).join(" "), build);

  const module = (...items) => `(module\n${items.flat().join("\n")}\n)\n`;
  return {
    core: module(
      kind("type"), kind("import"), kind("global"), kind("memory"), kind("data"),
      ` (table ${table} ${wide} ${wide} funcref)`,
      kind("elem"), kind("export"), given, kind("start"),
      [...core].map((name) => functions.get(name)), doors.map(stub),
    ),
    extras: module(
      kind("type"), [...imports].filter(([name]) => used.has(name)).map(([, part]) => part), asked,
      ` (elem (table ${table}) (i32.const ${size}) func ${doors.join(" ")})`,
      extras.map((name) => functions.get(name)),
    ),
  };
}
