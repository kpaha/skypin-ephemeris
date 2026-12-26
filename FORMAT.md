# AI translations of Wikipedia intros, version 1

For objects of "What is visible from the window" (android/PLAN.md §19) that have no Wikipedia article in a language of the
app: the intro of the English article, translated in advance by an AI model. One file per language and `manifest.json`,
made by `build.py` from `raw/tr/<lang>.jsonl` into `raw/out/`; tests: `python3 -B -m unittest test_build`.

Meant for the GitHub release `sights-wiki` of the mirror repository. **Not published yet.** It is apart from the release
`sights`: it is published at other times, and is keyed by Wikidata number, so it fits any base file.

Licence: the texts are derived from English Wikipedia, CC BY-SA 4.0. Whoever shows one must mark it as an AI translation,
link the source article and name the licence.

## `wiki-<lang>.bin.gz`

gzip (mtime 0, so the same texts give the same bytes); `<lang>` is a tag of the names files (`ru`, `pt-BR`, `zh-CN`, `id`…, not `en`).
Unpacked, all integers **big-endian**:

| Offset | Type | Field |
|---:|---|---|
| 0 | 4 B | magic `SKYW` |
| 4 | u16 | version `1` |
| 6 | u16 | reserved 0 |
| 8 | u32 | count |
| 12 | 8 B | language tag, ASCII, zero-padded |
| 20 | u32 | dataBytes: the sum of all lengths |
| 24 | count × u32 | Wikidata numbers (`Q84` → 84), strictly ascending: binary search |
| 24 + 4·count | count × u16 | byte length of each entry |
| 24 + 6·count | UTF-8 | entries back to back: the text, optionally followed by U+001F and the name |

- A reader rejects another magic or version, numbers out of order, and any file whose size is not 24 + 6·count + dataBytes
  or whose lengths do not add up to dataBytes. Offsets are a prefix sum of the lengths, built at opening.
- The text may contain line breaks (U+000A), no other control characters.
- The **name** is there only when Wikidata has none in this language, or a damaged one: it then replaces the name of the
  names file, and must be marked as made by AI in the object card.
- Left out: texts whose English source was cut at an abbreviation ("… north of St.", `whole()` in `batches.py`).

## manifest.json

```json
{
 "format": 1,
 "generated": "2026-12-26",
 "licence": "CC BY-SA 4.0: …",
 "files": [
  {"name": "wiki-kk.bin.gz", "lang": "kk", "count": 5781, "bytes": 1040308, "raw_bytes": 4505797, "sha256": "…"}
 ]
}
```

`bytes` and `sha256` are those of the gzip file, `raw_bytes` of the unpacked one. A language without translations is not
listed. A file on the phone is out of date when its sha256 differs. Readers skip entries they cannot use and unknown keys.

## Golden files

`python3 -B build.py golden` writes `android/core/sights/src/test/resources/golden-wiki/` from the invented texts in
`build.py` (`SAMPLES`): three languages, two- and four-byte numbers, a line break, entries with and without a name.
