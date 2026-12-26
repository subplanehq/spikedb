// Splits the engine in four: a core, which is loaded at the start, and text search, extras and regular
// expressions, which are loaded when a call first needs them. Each of the three has
// whatever only the functions named in DOORS use.
// In the core a door is a jump through a place in the function table that its file fills in when loaded.
import { createHash } from "node:crypto";

/**
 * The functions that begin each file. Every way from the core to one must first pass
 * `artery.core.need_text`, `need_extras` or `need_regex`, since without its file calling it stops the engine.
 * Each has to be `@inline(never)`, which tools/wasm-cc keeps for those in this list. A file may use everything in those before it, which are loaded first.
 */
const DOORS = {
  text: [
    "artery.capi.Json.words",
    "artery.capi.read_fusion",
    "artery.engine.Logged.index_text",
    "artery.engine.TextSearch.run",
    "artery.engine.add_text_fields",
    "artery.engine.text_parts",
    "artery.fusion.fuse",
  ],
  extras: [
    "artery.capi.Json.words_object",
    "artery.capi.build_lists",
    "artery.capi.change_columns",
    "artery.capi.count_arrays",
    "artery.capi.json_of_index_stats",
    "artery.capi.perform_extra",
    "artery.capi.put_arrays",
    "artery.capi.put_cell",
    "artery.capi.read_array",
    "artery.capi.read_columns",
    "artery.capi.read_index_options",
    "artery.capi.read_map_field",
    "artery.capi.read_merge_options",
    "artery.capi.read_query_extra",
    "artery.capi.read_rare_type",
    "artery.capi.read_update_options",
    "artery.capi.run_on_extra",
    "artery.core.check_nested_cells",
    "artery.core.check_nested_field",
    "artery.engine.Table.merge_locked",
    "artery.engine.Table.tidy",
    "artery.engine.Table.update",
    "artery.engine.TextSearch.combine",
    "artery.engine.TextSearch.combined",
    "artery.engine.TextSearch.rare_terms_of",
    "artery.engine.add_rare_fields",
    "artery.engine.find_upgrade",
    "artery.engine.fit_uint64",
    "artery.engine.gather_all_scores",
    "artery.engine.logged_as",
    "artery.engine.order_results",
    "artery.engine.plan_computed",
    "artery.engine.postfilter_fused",
    "artery.engine.postfilter_hits",
    "artery.engine.rebuild",
    "artery.engine.sort_batch",
    "artery.engine.work_out",
    "artery.filter.Parser.is_same",
    "artery.filter.Parser.made",
    "artery.filter.Parser.worked_out",
    "artery.filter.between_extra",
    "artery.filter.compare_extra",
    "artery.fusion.fuse_all",
    "artery.filter.narrow_by_labels",
    "artery.filter.narrow_test",
    "artery.filter.result_of",
    "artery.filter.times_in_step",
    "artery.filter.uint_const",
    "artery.filter.within_extra",
    "artery.storage.drop_table",
    "artery.storage.read_map_meaning",
    "artery.storage.renew_log",
    "artery.storage.replace_table",
    "artery.text.Index.matches",
    "artery.text.group_places",
    "artery.text.push_places",
  ],
  regex: [
    "artery.filter.Patterns.find_all",
    "artery.filter.Patterns.groups",
    "artery.filter.Patterns.matches",
    "artery.filter.Patterns.prepare",
    "artery.filter.Patterns.replace",
  ],
};

const NAME = String.raw`\$(?:"[^"]*"|[^\s()]+)`;
const all = (text, pattern) => [...text.matchAll(new RegExp(pattern, "gm"))].map((match) => match[1]);

/** The name in the source of what Blood compiled to `symbol`, without its hash. */
function plain(symbol) {
  return symbol.replace(/^\$?"?blood\$[\w.]*?_(?=artery\.)/, "").replace(/"?$/, "").replace(/\$[0-9a-f]{32}$/, "").replace(/_[0-9a-f]{16,}$/, "");
}

/** The files, each of which may use those before it. */
export const FILES = ["core", ...Object.keys(DOORS)];

/** `graph` says what each function uses. The functions that begin the files, each with its file. */
function doorsIn(graph, nameOf) {
  return Object.entries(DOORS).flatMap(([file, names]) => names.map((door) => {
    const found = [...graph.keys()].filter((id) => plain(nameOf(id)) === door);
    if (found.length === 0) throw new Error(`no function is called ${door}; is it still used, and @inline(never)?`);
    return found.map((id) => [id, file]); // One for each type it is used with.
  }).flat());
}

/**
 * The file that everything in `graph` goes to: the first that reaches it without opening the door of
 * another. `outside` is what can be reached from JavaScript and through the function table.
 */
export function assign(graph, outside, nameOf = (id) => id) {
  const doors = doorsIn(graph, nameOf);
  const home = new Map(doors);
  for (const file of FILES) {
    const next = file === "core" ? [...outside] : doors.filter(([, to]) => to === file).flatMap(([door]) => [...graph.get(door)]);
    while (next.length > 0) {
      const id = next.pop();
      if (home.has(id)) continue;
      home.set(id, file);
      next.push(...(graph.get(id) ?? []));
    }
  }
  return home;
}

/**
 * Splits `text`, a module as `wasm-dis` writes it with the names of its functions, into one text for each
 * file. `ranges` says where in memory the constants of each are. Leaves out what is exported and not `wanted`,
 * and everything that only that uses.
 */
export function split(text, ranges, wanted) {
  const parts = text.split(/\n(?= \()/);
  parts[parts.length - 1] = parts.at(-1).replace(/\n\)\s*$/, "");
  const kinds = Map.groupBy(parts.slice(1), (part) => /^ \((\w+)/.exec(part)[1]);
  kinds.set("export", kinds.get("export").filter((part) => wanted(/"(.*?)"/.exec(part)[1])));
  const kind = (name) => kinds.get(name) ?? [];
  const functions = new Map(kind("func").map((part) => [new RegExp(`^ \\(func (${NAME})`).exec(part)[1], part]));
  const calls = new Map([...functions].map(([name, part]) => [name, new Set(all(part, `\\((?:call|return_call|ref\\.func) (${NAME})`))]));
  const signature = (name, pattern) => all(functions.get(name).split("\n")[0], pattern);

  const doors = doorsIn(functions, (name) => name);
  const outside = [...kind("export"), ...kind("elem"), ...kind("start")].flatMap((part) => all(part, `(${NAME})`));
  const home = assign(calls, outside);
  const members = (file) => [...functions.keys()].filter((name) => home.get(name) === file);

  const [, table, size] = new RegExp(`\\(table (${NAME}) (\\d+) \\d+ funcref\\)`).exec(kind("table")[0]);
  const wide = Number(size) + doors.length;
  const stub = ([door], i) => {
    const params = signature(door, "\\(param \\S+ (\\w+)\\)");
    const type = `${params.map((param) => `(param ${param})`).join(" ")} ${signature(door, "(\\(result \\w+\\))").join("")}`;
    const passed = params.map((_, at) => `(local.get ${at})`).join(" ");
    return ` (func ${door} ${type}\n  (call_indirect ${table} ${type} ${passed} (i32.const ${Number(size) + i})))`;
  };

  // What a file gives to the later ones, under short names.
  const given = new Map(FILES.map((file) => [file, new Map()]));
  const give = (file, what, name, type, as) => {
    const have = given.get(file);
    const item = `(${what} ${name})`; // A memory and a table may have one name.
    if (!have.has(item)) have.set(item, as ?? `x${have.size.toString(36)}`);
    return ` (import "${file}" "${have.get(item)}" (${what} ${name} ${type}))`;
  };
  const [memory, ...limits] = kind("memory")[0].trim().slice("(memory ".length, -1).split(" ");
  // They share addresses and names of no meaning, so files of different builds must not load together.
  const build = createHash("sha256").update(text).update(JSON.stringify(DOORS)).digest("hex").slice(0, 12);

  // The constants, cut where another file's begin.
  const constants = kind("data").flatMap((part) => {
    const [, address, body] = /\(i32\.const (\d+)\) "(.*)"\)$/s.exec(part);
    const bytes = body.match(/\\[0-9a-f]{2}|\\?[^]/g);
    const cuts = [Number(address), ...Object.values(ranges).flat(), Number(address) + bytes.length].filter(
      (cut) => cut >= Number(address) && cut <= Number(address) + bytes.length).sort((a, b) => a - b);
    return cuts.slice(1).flatMap((to, i) => {
      const at = cuts[i];
      if (at === to) return [];
      const file = FILES.slice(1).find((one) => at >= ranges[one][0] && at < ranges[one][1]) ?? "core";
      return [[file, ` (data (i32.const ${at}) "${bytes.slice(at - Number(address), to - Number(address)).join("")}")`]];
    });
  });
  const constantsOf = (file) => constants.filter(([to]) => to === file).map(([, part]) => part);

  const module = (...items) => `(module\n${items.flat().join("\n")}\n)\n`;
  const later = Object.keys(DOORS).map((file) => {
    const own = members(file);
    const used = new Set(own.flatMap((name) => [...calls.get(name)]));
    const globals = new Set(own.flatMap((name) => all(functions.get(name), `\\(global\\.[gs]et (${NAME})`)));
    const asked = [
      give("core", "memory", memory, limits.join(" "), build),
      give("core", "table", table, `${wide} ${wide} funcref`),
    ];
    for (const part of kind("global")) {
      const [, name, type] = new RegExp(`global (${NAME}) (\\(mut \\w+\\)|\\w+)`).exec(part);
      if (globals.has(name)) asked.push(give("core", "global", name, type));
    }
    for (const name of used) {
      if (!functions.has(name) || home.get(name) === file) continue;
      // The door of a file that may not be there yet is taken from the core, as a jump.
      const from = FILES.indexOf(home.get(name)) < FILES.indexOf(file) ? home.get(name) : "core";
      asked.push(give(from, "func", name, signature(name, "(\\((?:param|result) [^)]*\\))").join(" ")));
    }
    const host = kind("import").filter((part) => used.has(new RegExp(`\\(func (${NAME})`).exec(part)?.[1]));
    const places = doors.flatMap(([door, to], i) => (to === file ? [` (elem (table ${table}) (i32.const ${Number(size) + i}) func ${door})`] : []));
    return [file, () => module(kind("type"), host, asked, exports(file), constantsOf(file), places, own.map((name) => functions.get(name)))];
  });
  const exports = (file) => [...given.get(file)].map(([item, as]) => ` (export "${as}" ${item})`);
  const core = module(
    kind("type"), kind("import"), kind("global"), kind("memory"), constantsOf("core"),
    ` (table ${table} ${wide} ${wide} funcref)`,
    kind("elem"), kind("export"), exports("core"), kind("start"),
    members("core").map((name) => functions.get(name)), doors.map(stub),
  );
  return { core, ...Object.fromEntries(later.map(([file, write]) => [file, write()])) };
}
