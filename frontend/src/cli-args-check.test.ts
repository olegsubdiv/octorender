import { describe, expect, it } from "vitest";
import { findBlockedFlag } from "./cli-args-check";

describe("findBlockedFlag", () => {
  it("null for empty or harmless args", () => {
    expect(findBlockedFlag("")).toBeNull();
    expect(findBlockedFlag("--cycles-device OPTIX")).toBeNull();
  });
  it("catches manager-owned flags", () => {
    expect(findBlockedFlag("-o C:\\out")).toBe("-o");
    expect(findBlockedFlag("--cycles-device OPTIX -b")).toBe("-b");
  });
  it("catches code-execution flags, including = form", () => {
    expect(findBlockedFlag("--python-expr=1+1")).toBe("--python-expr");
    expect(findBlockedFlag("-P script.py")).toBe("-P");
    expect(findBlockedFlag("--python-console")).toBe("--python-console");
  });
  it("ignores flag-like text inside quotes", () => {
    expect(findBlockedFlag('--render-output "-o not a flag"')).toBeNull();
  });
  it("does not false-positive on prefixes", () => {
    expect(findBlockedFlag("--samples 128")).toBeNull();
  });
});
