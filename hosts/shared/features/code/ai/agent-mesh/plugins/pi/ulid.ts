import { randomBytes } from "node:crypto";

// Crockford base32, matching the 26-character ULID form the agent-mesh daemon accepts.
const ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
const ULID_PATTERN = /^[0-9A-HJKMNP-TV-Z]{26}$/;

export function isUlid(value: unknown): value is string {
	return typeof value === "string" && ULID_PATTERN.test(value);
}

// 10 characters of millisecond timestamp followed by 16 characters of randomness.
export function makeUlid(nowMs: number): string {
	let time = "";
	let rest = Math.max(0, Math.floor(nowMs));
	for (let i = 0; i < 10; i++) {
		time = ALPHABET[rest % 32] + time;
		rest = Math.floor(rest / 32);
	}
	const bytes = randomBytes(16);
	let random = "";
	for (const byte of bytes) {
		random += ALPHABET[byte % 32];
	}
	return time + random;
}

// Returns a ULID strictly greater than `previous` so IDs created in the same millisecond stay ordered.
export function nextUlid(nowMs: number, previous: string): string {
	const fresh = makeUlid(nowMs);
	if (fresh > previous) return fresh;
	const chars = previous.split("");
	for (let i = chars.length - 1; i >= 0; i--) {
		const index = ALPHABET.indexOf(chars[i] ?? "");
		if (index < ALPHABET.length - 1) {
			chars[i] = ALPHABET[index + 1] ?? "";
			return chars.join("");
		}
		chars[i] = ALPHABET[0] ?? "";
	}
	return fresh;
}
