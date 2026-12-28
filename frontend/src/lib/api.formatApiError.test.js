import { formatApiError } from "./api";

describe("formatApiError", () => {
  test("renders object details without [object Object]", () => {
    const text = formatApiError({ code: "circuit_breaker_paused", spend_aud: 0.0, cap_aud: 2.0 });
    expect(text).not.toBe("[object Object]");
    expect(text.toLowerCase()).toContain("spend");
  });

  test("stringifies unknown object details", () => {
    const text = formatApiError({ foo: "bar" });
    expect(text).toContain("foo");
    expect(text).not.toBe("[object Object]");
  });

  test("keeps string details", () => {
    expect(formatApiError("Not authenticated")).toBe("Not authenticated");
  });
});
