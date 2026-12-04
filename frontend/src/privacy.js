// Keep these checks aligned with faq/privacy.py and the shared privacy fixtures.
const email = /[\p{L}\p{N}_.+%-]+\s*(?:@|\[at\]|\(at\))\s*[\p{L}\p{N}_-]+/iu;
const pan = /(?<![a-z0-9])(?:[a-z][\s.-]*){5}(?:\p{Nd}[\s.-]*){4}[a-z](?![a-z0-9])/iu;
const labeled = /\b(?:pan|aadhaa?r|aadhar|otp|one[ -]time (?:password|code|pin)|verification code|account|a\/c|acct|folio|mobile|phone|tel(?:ephone)?)(?:[\s._-]*(?:card|number|no|id|code|is))*\s*[:=#.-]?\s*(?:₹\s*|[a-z]{0,6}[- /]*)?\p{Nd}/iu;

export function containsIdentifier(question) {
  const text = question.normalize('NFKC').replace(/\p{Cf}/gu, '').replace(/\p{Pd}/gu, '-');
  if (email.test(text) || pan.test(text) || labeled.test(text)) return true;

  for (const match of text.matchAll(/\p{Nd}(?:[\s().,/_+\-]*\p{Nd})*/gu)) {
    const value = match[0];
    const digits = value.match(/\p{Nd}/gu).length;
    if (digits < 4) continue;
    if (digits <= 6 && /^(?:\p{Nd}{1,3}(?:,\p{Nd}{3})+|\p{Nd}+(?:\.\p{Nd}+)?)$/u.test(value)) {
      const before = text.slice(0, match.index);
      const after = text.slice(match.index + value.length);
      if (/(?:₹|\bINR|\bRs\.?)\s*$/i.test(before) || /^\s*(?:rupees\b|%)/i.test(after)) continue;
    }
    return true;
  }
  return false;
}
