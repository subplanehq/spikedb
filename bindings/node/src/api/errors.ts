/** Why a call failed. The names follow `spike.core.Error`, whose codes are part of the C ABI. */
export type ErrorKind =
  | "Invalid" | "Dimension" | "Parse" | "NotFound" | "Exists" | "Corrupt" | "Version" | "Io"
  | "Locked" | "Poisoned" | "Unsupported" | "Closed" | "Trap";

const KINDS: ErrorKind[] = [
  "Invalid", "Dimension", "Parse", "NotFound", "Exists", "Corrupt", "Version", "Io", "Locked",
  "Poisoned", "Unsupported",
];

/** Every failure this package raises itself or passes on from the engine. */
export class SpikeError extends Error {
  declare readonly kind: ErrorKind;
  constructor(kind: ErrorKind, message: string) {
    super(message);
    this.name = "SpikeError";
    Object.defineProperty(this, "kind", { value: kind, enumerable: true });
  }
}

/** The error for a nonzero C ABI status. */
export function errorOf(status: number, message: string): SpikeError {
  if (status === 100) return new SpikeError("Closed", message || "this handle is closed");
  const kind = KINDS[status - 1] ?? "Trap";
  return new SpikeError(kind, message || kind);
}
