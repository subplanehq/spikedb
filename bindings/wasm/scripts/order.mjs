// Chooses the order of a module's functions. gzip finds what repeats only within 32 KB, and much of
// the engine is the same steps over other types, so functions that share the most go side by side.

/** Bytes in the runs compared. */
const RUN = 5;
const WINDOW = 32_000;

/** Reads the unsigned number at `at` in `bytes`, and returns it with the place after it. */
export function number(bytes, at) {
  let value = 0;
  for (let shift = 0; ; shift += 7) {
    const byte = bytes[at++];
    value += (byte & 127) * 2 ** shift;
    if (byte < 128) return [value, at];
  }
}

/** The bytes of `value` as WebAssembly writes numbers. */
function written(value) {
  const out = [];
  for (; value > 127; value = Math.floor(value / 128)) out.push((value % 128) | 128);
  return [...out, value];
}

/** The module's sections, as kind, start of the whole and of the contents, and end. */
export function* sections(module) {
  for (let at = 8; at < module.length; ) {
    const [length, start] = number(module, at + 1);
    yield { kind: module[at], at, start, end: start + length };
    at = start + length;
  }
}

/** The body of each function in `module`. */
function bodies(module) {
  const code = [...sections(module)].find(({ kind }) => kind === 10);
  let [count, at] = number(module, code.start);
  return Array.from({ length: count }, () => {
    const [length, start] = number(module, at);
    at = start + length;
    return module.subarray(start, at);
  });
}

/** How many functions `module` imports. */
function imported(module) {
  const section = [...sections(module)].find(({ kind }) => kind === 2);
  if (!section) return 0;
  let [count, at] = number(module, section.start);
  const skip = () => ([, at] = number(module, at));
  const limits = () => {
    const most = module[at++] & 1;
    skip();
    if (most) skip();
  };
  let functions = 0;
  for (; count > 0; count--) {
    for (let names = 0; names < 2; names++) {
      const [length, start] = number(module, at);
      at = start + length;
    }
    const kind = module[at++];
    if (kind === 0) functions++, skip();
    else if (kind === 1) at++, limits();
    else if (kind === 2) limits();
    else at += 2; // A global: its type, and whether it changes.
  }
  return functions;
}

/** The places of `parts`, each after those it shares the most runs with. */
export function similar(parts) {
  const places = new Map();
  const runs = parts.map((part, i) => {
    const own = new Set();
    for (let at = 0; at + RUN <= part.length; at++) own.add(part.toString("latin1", at, at + RUN));
    for (const run of own) places.has(run) ? places.get(run).push(i) : places.set(run, [i]);
    return [...own];
  });
  const held = new Map();
  const shared = parts.map(() => 0);
  const left = new Set(parts.keys());
  const order = [];
  let [first, size] = [0, 0];
  let next = parts.reduce((most, part, i) => (part.length > parts[most].length ? i : most), 0);
  for (;;) {
    order.push(next);
    left.delete(next);
    size += parts[next].length;
    for (const run of runs[next]) {
      const count = held.get(run) ?? 0;
      held.set(run, count + 1);
      if (count === 0) for (const i of places.get(run)) shared[i]++;
    }
    for (; size > WINDOW && first < order.length - 1; first++) {
      size -= parts[order[first]].length;
      for (const run of runs[order[first]]) {
        const count = held.get(run);
        held.set(run, count - 1);
        if (count === 1) for (const i of places.get(run)) shared[i]--;
      }
    }
    if (left.size === 0) return order;
    let best = -1;
    for (const i of left) {
      const share = shared[i] / (runs[i].length + 20) ** 0.9;
      if (share > best) [best, next] = [share, i];
    }
  }
}

/** `module` with names for its functions that sort in the order `similar` gives. */
export function named(module) {
  const skip = imported(module);
  const place = new Map(similar(bodies(module)).map((i, at) => [i, at]));
  const names = [...written(place.size)];
  for (let i = 0; i < place.size; i++) names.push(...written(skip + i), 6, ...Buffer.from(String(place.get(i)).padStart(6, "0")));
  const contents = [4, ...Buffer.from("name"), 1, ...written(names.length), ...names];
  const rest = [...sections(module)].filter(({ kind }) => kind !== 0).map(({ at, end }) => module.subarray(at, end));
  return Buffer.concat([module.subarray(0, 8), ...rest, Buffer.from([0, ...written(contents.length), ...contents])]);
}
