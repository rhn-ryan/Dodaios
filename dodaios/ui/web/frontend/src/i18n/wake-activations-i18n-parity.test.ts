/**
 * Locale parity for the Wake Word "Recent activations" panel.
 *
 * `WakeActivationsPanel.tsx` reads `settings_view.wake_word.activations.*`
 * (including `decision.*`). A key missing in any shipped locale renders as the
 * raw dotted key string in that language, which TypeScript cannot catch.
 */
import { describe, expect, it } from "vitest";
import en from "./locales/en.json";
import de from "./locales/de.json";
import es from "./locales/es.json";
import pt from "./locales/pt.json";
import zh from "./locales/zh.json";

type Loc = Record<string, unknown>;

const NS = "settings_view.wake_word.activations";

const EXPECTED_KEYS = [
  "title",
  "description",
  "refresh",
  "loading",
  "error",
  "empty",
  "diag",
  "marked_me",
  "marked_not_me",
  "me",
  "not_me",
  "suggest_strict",
  "enable_strict",
  "decision.fired",
  "decision.suppressed_silence",
  "decision.suppressed_echo",
  "decision.suppressed_no_speech",
  "decision.suppressed_room_noise",
  "decision.suppressed_no_followup",
] as const;

function flatten(obj: Loc, prefix = ""): string[] {
  const out: string[] = [];
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v)) {
      out.push(...flatten(v as Loc, key));
    } else {
      out.push(key);
    }
  }
  return out;
}

function namespaceAt(loc: Loc, path: string): Loc {
  let cur: unknown = loc;
  for (const part of path.split(".")) {
    cur = (cur as Loc | undefined)?.[part];
  }
  return (cur ?? {}) as Loc;
}

function valueAt(loc: Loc, path: string): unknown {
  let cur: unknown = loc;
  for (const part of path.split(".")) {
    if (!cur || typeof cur !== "object") return undefined;
    cur = (cur as Loc)[part];
  }
  return cur;
}

function placeholders(text: string): string[] {
  return [...new Set(Array.from(text.matchAll(/\{(\w+)\}/g), (m) => m[1]))].sort();
}

const OTHER_LOCALES = [
  ["de", de],
  ["es", es],
  ["pt", pt],
  ["zh", zh],
] as const;

const ALL_LOCALES = [["en", en], ...OTHER_LOCALES] as const;

describe("wake activations i18n parity", () => {
  it("en defines all 19 expected settings_view.wake_word.activations.* leaf keys", () => {
    const enKeys = flatten(namespaceAt(en as Loc, NS)).sort();
    expect(enKeys).toEqual([...EXPECTED_KEYS].sort());
    expect(enKeys).toHaveLength(19);
  });

  for (const [lang, loc] of OTHER_LOCALES) {
    it(`${lang} has the exact same settings_view.wake_word.activations.* keys as en`, () => {
      const enKeys = new Set(flatten(namespaceAt(en as Loc, NS)));
      const langKeys = new Set(flatten(namespaceAt(loc as Loc, NS)));
      const missing = [...enKeys].filter((k) => !langKeys.has(k));
      const extra = [...langKeys].filter((k) => !enKeys.has(k));
      expect({ missing, extra }).toEqual({ missing: [], extra: [] });
    });
  }

  for (const [lang, loc] of ALL_LOCALES) {
    it(`${lang}: every activations value is a non-empty localized string and never a raw key`, () => {
      const ns = namespaceAt(loc as Loc, NS);
      const enNs = namespaceAt(en as Loc, NS);

      for (const relKey of EXPECTED_KEYS) {
        const fullKey = `${NS}.${relKey}`;
        const val = valueAt(ns, relKey);
        expect(typeof val, `${lang}:${fullKey}`).toBe("string");
        const str = val as string;
        expect(str.trim().length, `${lang}:${fullKey} empty`).toBeGreaterThan(0);
        expect(str, `${lang}:${fullKey} raw key`).not.toBe(fullKey);
        expect(str, `${lang}:${fullKey} raw key prefix`).not.toMatch(/^settings_view\.wake_word\./);

        const enVal = String(valueAt(enNs, relKey) ?? "");
        expect(placeholders(str), `${lang}:${fullKey} placeholders`).toEqual(placeholders(enVal));
      }
    });
  }
});
