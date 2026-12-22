import { describe, expect, it } from "vitest";
import { keyBytes, pushSupport, signInCode } from "./app";

describe("installed app", () => {
  it("explains why notifications cannot be turned on", () => {
    expect(pushSupport("iPhone", false, false, "")).toBe("ios-install");
    expect(pushSupport("iPhone", true, true, "default")).toBeNull();
    expect(pushSupport("Android", false, false, "")).toBe("unsupported");
    expect(pushSupport("Android", true, true, "denied")).toBe("blocked");
    expect(pushSupport("Android", false, true, "granted")).toBeNull();
  });

  it("decodes the server key", () => {
    expect([...keyBytes("-_8B")]).toEqual([251, 255, 1]);
  });

  it("takes a sign-in link or a bare code", () => {
    const code = "Ab3_-x9ZAb3_-x9ZAb3_-x9ZAb3_-x9Z";
    expect(signInCode(` https://pc.tail1.ts.net/auth?code=${code} `)).toBe(code);
    expect(signInCode(code)).toBe(code);
    expect(signInCode("hello")).toBeNull();
    expect(signInCode("https://pc.tail1.ts.net/")).toBeNull();
  });
});
