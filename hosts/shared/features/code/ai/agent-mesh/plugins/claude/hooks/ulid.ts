// Crockford base32, the same alphabet and 26-character form the daemon accepts.
const ALPHABET = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'
const ULID_PATTERN = /^[0-9A-HJKMNP-TV-Z]{26}$/

export function isUlid(value: unknown): value is string {
  return typeof value === 'string' && ULID_PATTERN.test(value)
}

// 10 characters of the millisecond timestamp, then 16 of randomness.
export function makeUlid(nowMs: number): string {
  let time = ''
  let rest = Math.max(0, Math.floor(nowMs))
  for (let i = 0; i < 10; i++) {
    time = ALPHABET[rest % 32] + time
    rest = Math.floor(rest / 32)
  }
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  let random = ''
  for (const byte of bytes) random += ALPHABET[byte % 32]
  return time + random
}

// A ULID greater than `previous`, so IDs made in one millisecond keep their order.
export function nextUlid(nowMs: number, previous: string): string {
  const fresh = makeUlid(nowMs)
  if (fresh > previous) return fresh
  const chars = previous.split('')
  for (let i = chars.length - 1; i >= 0; i--) {
    const index = ALPHABET.indexOf(chars[i] ?? '')
    if (index < ALPHABET.length - 1) {
      chars[i] = ALPHABET[index + 1] ?? ''
      return chars.join('')
    }
    chars[i] = ALPHABET[0] ?? ''
  }
  return fresh
}
