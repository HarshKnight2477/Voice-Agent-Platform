import { describe, expect, it } from "vitest";
import { safeNext } from "@/features/auth/auth-layout";

describe("safeNext (where sign-in returns to)", () => {
  it("keeps paths on this site", () => {
    expect(safeNext("/accept-invitation?token=abc")).toBe("/accept-invitation?token=abc");
    expect(safeNext("/home")).toBe("/home");
  });

  it("refuses anything that could leave the site", () => {
    for (const value of ["https://evil.example", "//evil.example", "/\\evil.example", "evil", "", null]) {
      expect(safeNext(value)).toBeNull();
    }
  });
});
