import { describe, expect, it } from "vitest";
import { copyName } from "./names";

describe("the name of a copy", () => {
  it("adds (copy) once, then numbers further copies", () => {
    expect(copyName("Experiment 1", ["Experiment 1"])).toBe("Experiment 1 (copy)");
    expect(copyName("Experiment 1", ["Experiment 1", "Experiment 1 (copy)"])).toBe("Experiment 1 (copy 2)");
    // a copy of a copy is numbered, not nested
    expect(copyName("Experiment 1 (copy)", ["Experiment 1", "Experiment 1 (copy)"])).toBe("Experiment 1 (copy 2)");
    expect(copyName("Experiment 1 (copy 2)", ["Experiment 1 (copy)", "Experiment 1 (copy 2)"])).toBe("Experiment 1 (copy 3)");
  });
});
