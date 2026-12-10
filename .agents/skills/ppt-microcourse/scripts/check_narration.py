#!/usr/bin/env python3
"""Compare approved narration with the actual spoken block prepared for TTS."""
import argparse
import hashlib
import json
from pathlib import Path


def normalized(text):
    # Normalize transport only. Preserve every spoken character and punctuation.
    return text.lstrip('\ufeff').replace('\r\n', '\n').replace('\r', '\n').strip()


def inspect(script, spoken, approved_hash, terms):
    script, spoken = normalized(script), normalized(spoken)
    digest = hashlib.sha256(script.encode('utf-8')).hexdigest()
    issues = []
    if not script:
        issues.append('empty_script')
    if digest != approved_hash.lower():
        issues.append('approved_script_fingerprint_mismatch')
    if script != spoken:
        issues.append('prompt_spoken_text_differs')
    missing = [term for term in terms if term not in script]
    if missing:
        issues.append('required_core_terms_missing')
    position = next((i for i, (a, b) in enumerate(zip(script, spoken)) if a != b), None)
    if script != spoken and position is None:
        position = min(len(script), len(spoken))
    return {'pass': not issues, 'issues': issues, 'script_sha256': digest,
            'missing_terms': missing, 'first_difference_character_1_based': None if position is None else position + 1,
            'scope': 'text consistency only; does not establish user approval, semantic accuracy or pronunciation'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', required=True, help='approved script text file')
    parser.add_argument('--spoken-text', required=True, help='actual spoken block extracted from final prompt')
    parser.add_argument('--approved-sha256', required=True, help='fingerprint stored when this version was approved')
    parser.add_argument('--terms', help='JSON array of exact core terms required in this passage')
    parser.add_argument('--report', required=True)
    args = parser.parse_args()
    try:
        inputs = [Path(args.script), Path(args.spoken_text)]
        if args.terms:
            inputs.append(Path(args.terms))
        report = Path(args.report)
        if report.resolve() in [p.resolve() for p in inputs]:
            raise ValueError('report must not overwrite an input')
        terms = json.loads(Path(args.terms).read_text(encoding='utf-8')) if args.terms else []
        if not isinstance(terms, list) or any(not isinstance(t, str) or not t.strip() for t in terms):
            raise ValueError('terms must be a JSON array of nonempty strings')
        result = inspect(Path(args.script).read_text(encoding='utf-8'),
                         Path(args.spoken_text).read_text(encoding='utf-8'), args.approved_sha256, terms)
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['pass'] else 2
    except (OSError, ValueError) as exc:
        print(json.dumps({'pass': False, 'error': str(exc)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
