// Small text helpers that run in one pass over the text (KRCS 1 Dec 2026, SonarQube S5852): they replace patterns
// such as /<[^>]+>/ or /\s*\([^)]*\)/ that SonarQube flags because a regular expression can take a very long time on
// some inputs. Each one gives exactly the same result as the pattern it replaces (tested against it).

const isWs = (c) => c !== undefined && /\s/.test(c)
const isLineEnd = (c) => c === '\n' || c === '\r' || c === '\u2028' || c === '\u2029'
// case-insensitive indexOf, compared piece by piece so positions always match the original text
const ciIndexOf = (s, word, from) => {
  for (let p = from; p + word.length <= s.length; p += 1) if (s.slice(p, p + word.length).toLowerCase() === word) return p
  return -1
}

// same as s.replace(/<[^>]+>/g, '')
export function stripTags(s) {
  s = String(s)
  let out = ''
  let i = 0
  while (i < s.length) {
    if (s[i] === '<') {
      const j = s.indexOf('>', i + 1)
      if (j > i + 1) { i = j + 1; continue }
    }
    out += s[i]
    i += 1
  }
  return out
}

// same as s.replace(/\s*\([^)]*\)/g, '') ; oneSpace: same as s.replace(/ ?([(][^)]*[)])/g, '')
export function removeBrackets(s, { oneSpace = false } = {}) {
  s = String(s)
  let out = ''
  let i = 0
  while (i < s.length) {
    if (s[i] === '(') {
      const j = s.indexOf(')', i + 1)
      if (j >= 0) {
        if (oneSpace) { if (out.endsWith(' ')) out = out.slice(0, -1) } else { while (out.length && isWs(out[out.length - 1])) out = out.slice(0, -1) }
        i = j + 1
        continue
      }
    }
    out += s[i]
    i += 1
  }
  return out
}

// same as s.replace(/\s*\([^)]*\)\s*$/, '')
export function removeEndBracket(s) {
  s = String(s)
  let k = s.length
  while (k > 0 && isWs(s[k - 1])) k -= 1
  if (k === 0 || s[k - 1] !== ')') return s
  const close = k - 1
  const before = s.lastIndexOf(')', close - 1)
  const open = s.indexOf('(', before + 1)
  if (open < 0 || open > close) return s
  let start = open
  while (start > 0 && isWs(s[start - 1])) start -= 1
  return s.slice(0, start)
}

// same as s.replace(/,?\s*compared with.*$/i, '')
export function cutComparedWith(s) {
  s = String(s)
  let from = 0
  for (;;) {
    const c = ciIndexOf(s, 'compared with', from)
    if (c < 0) return s
    let tailOk = true
    for (let i = c + 13; i < s.length; i += 1) if (isLineEnd(s[i])) { tailOk = false; break }
    if (tailOk) {
      let p = c
      while (p > 0 && isWs(s[p - 1])) p -= 1
      if (p > 0 && s[p - 1] === ',') p -= 1
      return s.slice(0, p)
    }
    from = c + 1
  }
}

// same as (s.match(/said no to\s+(.+)$/i) || [])[1]
export function afterSaidNo(s) {
  s = String(s)
  let from = 0
  for (;;) {
    const at = ciIndexOf(s, 'said no to', from)
    if (at < 0) return undefined
    const j = at + 10
    let k = j
    while (k < s.length && isWs(s[k])) k += 1
    if (k > j) {
      // .+ to the end of the text, with no line break; \s+ gives back spaces when nothing is left
      for (let m = k === s.length ? k - 1 : k; m > j; m -= 1) {
        const tail = s.slice(m)
        if (tail.length && ![...tail].some(isLineEnd)) return tail
        if (m < k) break
      }
    }
    from = at + 1
  }
}

// same as (s.match(/locked.*?(\d+)\s*seconds/i) || [])[1]
export function lockedSeconds(s) {
  s = String(s)
  let from = 0
  for (;;) {
    const at = ciIndexOf(s, 'locked', from)
    if (at < 0) return undefined
    for (let i = at + 6; i < s.length && !isLineEnd(s[i]); i += 1) {
      if (s[i] >= '0' && s[i] <= '9') {
        let e = i
        while (e < s.length && s[e] >= '0' && s[e] <= '9') e += 1
        let w = e
        while (w < s.length && isWs(s[w])) w += 1
        if (s.slice(w, w + 7).toLowerCase() === 'seconds') return s.slice(i, e)
      }
    }
    from = at + 1
  }
}

// same as s.match(/\s*\(([^()]*outbreak definition[^()]*)\)\s*\.?\s*$/): { index, text } or null
export function endNote(s, words = 'outbreak definition') {
  s = String(s)
  let k = s.length
  while (k > 0 && isWs(s[k - 1])) k -= 1
  if (k > 0 && s[k - 1] === '.') k -= 1
  while (k > 0 && isWs(s[k - 1])) k -= 1
  if (k === 0 || s[k - 1] !== ')') return null
  const close = k - 1
  const open = s.lastIndexOf('(', close - 1)
  if (open < 0) return null
  const text = s.slice(open + 1, close)
  if (text.includes(')') || !text.includes(words)) return null
  let index = open
  while (index > 0 && isWs(s[index - 1])) index -= 1
  return { index, text }
}

// same as s.match(/\.\s+([^"]*?)\s+definition:\s*"([\s\S]*?)"\s*\.?\s*$/): { index, source, definition } or null
export function endDefinition(s) {
  s = String(s)
  // the closing quote: the last " with only spaces and at most one full stop after it
  let k = s.length
  while (k > 0 && isWs(s[k - 1])) k -= 1
  if (k > 0 && s[k - 1] === '.') k -= 1
  while (k > 0 && isWs(s[k - 1])) k -= 1
  if (k === 0 || s[k - 1] !== '"') return null
  const closeQuote = k - 1
  for (let p = s.indexOf('.'); p >= 0; p = s.indexOf('.', p + 1)) {
    let a = p + 1
    while (a < s.length && isWs(s[a])) a += 1
    if (a === p + 1) continue
    // the source runs (with no ") up to the first spaces + "definition:" + spaces + "
    for (let q = a; q < s.length && s[q] !== '"'; q += 1) {
      if (!isWs(s[q])) continue
      let r = q
      while (r < s.length && isWs(s[r])) r += 1
      if (!s.startsWith('definition:', r)) continue
      let o = r + 11
      while (o < s.length && isWs(s[o])) o += 1
      if (s[o] !== '"' || o >= closeQuote) continue
      return { index: p, source: s.slice(a, q), definition: s.slice(o + 1, closeQuote) }
    }
  }
  return null
}

// a random id from the browser's secure generator (SonarQube S2245); works on http too, unlike crypto.randomUUID
export function randomId() {
  const b = new Uint8Array(12)
  crypto.getRandomValues(b)
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
}
