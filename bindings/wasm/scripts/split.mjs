import { createHash } from "node:crypto";

const DOORS = {
  text: [
    "spike.capi.Json.words",
    "spike.capi.read_fusion",
    "spike.engine.Logged.index_text",
    "spike.engine.TextSearch.run",
    "spike.engine.add_text_fields",
    "spike.engine.text_parts",
    "spike.fusion.fuse",
  ],
  extras: [
    "spike.capi.Json.words_object",
    "spike.capi.build_lists",
    "spike.capi.change_columns",
    "spike.capi.count_arrays",
    "spike.capi.json_of_index_stats",
    "spike.capi.perform_extra",
    "spike.capi.put_arrays",
    "spike.capi.put_rare_field",
    "spike.capi.read_columns",
    "spike.capi.read_index_options",
    "spike.capi.read_nested_field",
    "spike.capi.read_merge_options",
    "spike.capi.read_query_extra",
    "spike.capi.read_rare_column",
    "spike.capi.read_rare_type",
    "spike.capi.read_rare_values",
    "spike.capi.read_update_options",
    "spike.capi.run_on_extra",
    "spike.core.check_nested_cells",
    "spike.core.check_nested_field",
    "spike.engine.Table.merge_locked",
    "spike.engine.Table.tidy",
    "spike.engine.Table.update",
    "spike.engine.TextSearch.combine",
    "spike.engine.TextSearch.combined",
    "spike.engine.TextSearch.rare_terms_of",
    "spike.engine.add_rare_fields",
    "spike.engine.check_order",
    "spike.engine.delete_and_tidy",
    "spike.engine.find_upgrade",
    "spike.engine.fit_uint64",
    "spike.engine.gather_all_scores",
    "spike.engine.logged_as",
    "spike.engine.order_results",
    "spike.engine.plan_computed",
    "spike.engine.postfilter_fused",
    "spike.engine.postfilter_hits",
    "spike.engine.rebuild",
    "spike.engine.sort_batch",
    "spike.engine.work_out",
    "spike.filter.Parser.is_same",
    "spike.filter.Parser.made",
    "spike.filter.Parser.worked_out",
    "spike.filter.between_extra",
    "spike.filter.compare_extra",
    "spike.fusion.fuse_all",
    "spike.filter.narrow_by_labels",
    "spike.filter.narrow_test",
    "spike.filter.result_of",
    "spike.filter.times_in_step",
    "spike.filter.uint_const",
    "spike.filter.within_extra",
    "spike.storage.drop_table",
    "spike.storage.read_rare_meaning",
    "spike.storage.renew_log",
    "spike.storage.replace_table",
    "spike.text.Index.matches",
    "spike.text.group_places",
    "spike.text.push_places",
  ],
  regex: [
    "spike.filter.Patterns.find_all",
    "spike.filter.Patterns.groups",
    "spike.filter.Patterns.matches",
    "spike.filter.Patterns.prepare",
    "spike.filter.Patterns.replace",
  ],
};

const NAME = String.raw`\$(?:"[^"]*"|[^\s()]+)`;
const all = (text, pattern) => [...text.matchAll(new RegExp(pattern, "gm"))].map((match) => match[1]);

function plain(symbol) {
  return symbol.replace(/^\$?"?blood\$[\w.]*?_(?=spike\.)/, "").replace(/"?$/, "").replace(/\$[0-9a-f]{32}$/, "").replace(/_[0-9a-f]{16,}$/, "");
}

/** The files, each of which may use those before it. */
export const FILES = ["core", ...Object.keys(DOORS)];

function doorsIn(graph, nameOf) {
  return Object.entries(DOORS).flatMap(([file, names]) => names.map((door) => {
    const found = [...graph.keys()].filter((id) => plain(nameOf(id)) === door);
    if (found.length === 0) throw new Error(`no function is called ${door}; is it still used, and @inline(never)?`);
    return found.map((id) => [id, file]);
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

  const given = new Map(FILES.map((file) => [file, new Map()]));
  const give = (file, what, name, type, as) => {
    const have = given.get(file);
    const item = `(${what} ${name})`;
    if (!have.has(item)) have.set(item, as ?? `x${have.size.toString(36)}`);
    return ` (import "${file}" "${have.get(item)}" (${what} ${name} ${type}))`;
  };
  const [memory, ...limits] = kind("memory")[0].trim().slice("(memory ".length, -1).split(" ");
  const build = createHash("sha256").update(text).update(JSON.stringify(DOORS)).digest("hex").slice(0, 12);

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
