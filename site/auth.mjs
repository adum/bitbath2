export const utf8 = new TextEncoder();
export const hex = bytes => Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
export const random = size => hex(crypto.getRandomValues(new Uint8Array(size)));
export const digest = async value => hex(await crypto.subtle.digest("SHA-256", utf8.encode(value)));

// The production adum account. Display names and email addresses aren't credentials.
export const adminAccountId = "773d879d-4a53-41fe-8154-a4020f0bc189";

export async function tokenHash(request) {
  const match = /^Bearer ([a-f0-9]{64})$/.exec(request.headers.get("Authorization") || "");
  return match && digest(match[1]);
}

// Compare fixed-size derived keys without exiting on the first differing byte.
export function matches(a, b) {
  let different = a.length ^ b.length;
  for (let i = 0; i < a.length; i++) different |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return different === 0;
}

// Use separate per-IP attempt counts for account and admin sign-ins.
export async function overLimit(db, request, scope, limit) {
  const now = Date.now();
  const source = await digest(scope + (request.headers.get("CF-Connecting-IP") || "local"));
  const [, attempts] = await db.batch([
    db.prepare("DELETE FROM auth_attempts WHERE until <= ?").bind(now),
    db.prepare("INSERT INTO auth_attempts (source, until, attempts) VALUES (?, ?, 1) ON CONFLICT(source) DO UPDATE SET attempts = attempts + 1 RETURNING attempts")
      .bind(source, now + 10 * 60 * 1000),
  ]);
  return attempts.results[0].attempts > limit;
}
