import argparse
import json
import random
import time


PROSE_TOPICS = [
    (
        "Distributed corpus preprocessing pipelines transform heterogeneous web scrapes into "
        "deterministic token streams for transformer pretraining. Each worker node strips markup, "
        "collapses control characters, filters degenerate repetition, and masks personal "
        "identifiers before emitting canonical JSONL slices to object storage."
    ),
    (
        "Retrieval augmented generation systems depend on high signal documents free of cookie "
        "consent banners, navigation chrome, and embedded tracking scripts. Streaming document "
        "partitioners preserve semantic record boundaries so downstream embedding models receive "
        "coherent technical passages across parallel compute pools."
    ),
    (
        "Fault tolerant task orchestration relies on sliding window leases, idempotent chunk "
        "manifests, and cross-partition deduplication. By hashing whitespace normalized text "
        "across worker outputs, the aggregator eliminates duplicate web mirrors without loading "
        "entire multi-gigabyte datasets into coordinator memory."
    ),
    (
        "Data provenance and privacy compliance require automated scrubbing of leaked API keys, "
        "session tokens, email addresses, and network endpoints prior to model fine tuning. "
        "Audit summaries record retention ratios, drop reason distributions, and bounded sample "
        "diffs for human verification."
    ),
]

SOURCES = ["commoncrawl", "arxiv_mirror", "tech_docs", "wiki_dump", "forum_archive"]

BOILERPLATE_LINES = [
    "Click here to accept cookies",
    "All rights reserved",
    "Subscribe to our newsletter",
    "Skip to main content",
    "Terms of Service | Privacy Policy",
]

SHORT_FRAGMENTS = [
    "Loading please wait...",
    "404 page not found",
    "Click here for more details.",
    "JavaScript is required to view this page.",
]

SYMBOL_DUMPS = [
    "{}[]$$%%^^&&**!!@@##~~{}[]$$%%^^&&**!!@@##~~",
    "=== --- +++ *** /// ||| <<< >>> ### @@@ $$$ %%% ^^^",
    "[{()}] <> $$ %% ^^ && ** ## @@ !! ?? :: ;;",
]

REPETITION_LOOPS = [
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa spam loop",
    "- - - - - - - - - - - - - - - - - - - - - - - -",
    "buy now! buy now! buy now! buy now! buy now! buy now! buy now! buy now! buy now!",
]


def _make_dirty_prose(idx: int) -> str:
    """Build a realistic dirty document containing prose, HTML, boilerplate, mojibake, and PII."""
    base_prose = PROSE_TOPICS[idx % len(PROSE_TOPICS)]
    extra_prose = PROSE_TOPICS[(idx + 1) % len(PROSE_TOPICS)]
    bp_top = BOILERPLATE_LINES[idx % len(BOILERPLATE_LINES)]
    bp_bottom = BOILERPLATE_LINES[(idx + 2) % len(BOILERPLATE_LINES)]

    pii_fragments = []
    if idx % 2 == 0:
        pii_fragments.append(f"Contact engineering{idx}@example.org or 415-555-{1000 + (idx % 8999):04d}.")
    if idx % 3 == 0:
        pii_fragments.append(
            f"Server 192.168.{(idx % 200) + 1}.{(idx % 240) + 1} used token "
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U."
        )
    if idx % 4 == 0:
        pii_fragments.append(
            "Fallback credentials sk-test1234567890abcdef1234 and AKIAIOSFODNN7EXAMPLE "
            "with ghp_1234567890abcdef1234567890abcdef1234 were rotated."
        )

    mojibake = "\ufeff" if idx % 3 == 0 else ""
    ctrl = "\x00\x07" if idx % 5 == 0 else ""
    quote = "system\u00e2\u20ac\u2122s" if idx % 2 == 0 else "system's"

    return (
        f"{mojibake}<div class=\"article\">"
        f"<script>window.__track={idx};</script>"
        f"<style>.ad{{display:none}}</style>"
        f"<p>{bp_top}</p>"
        f"<p>Record {idx} &mdash; {quote} analysis &amp; validation: {base_prose}{ctrl} {extra_prose} "
        f"{' '.join(pii_fragments)}</p>"
        f"<p>{bp_bottom}</p>"
        f"</div>"
    )


def generate_dirty_text(
    filename: str = "dirty_benchmark_corpus.jsonl",
    num_docs: int = 5000,
    fmt: str = "jsonl",
):
    """Generate a synthetic dirty JSONL or TXT corpus with HTML, boilerplate, PII, noise, and duplicates."""
    print(f"Generating realistic dirty {fmt.upper()} corpus with {num_docs} docs -> {filename}...")
    start_time = time.time()

    if num_docs <= 0:
        raise ValueError("num_docs must be positive")

    dup_count = int(num_docs * 0.10) if num_docs >= 2 else 0
    base_count = num_docs - dup_count

    records = []
    for i in range(base_count):
        bucket = i % 10
        if bucket == 7:
            text = SHORT_FRAGMENTS[i % len(SHORT_FRAGMENTS)]
        elif bucket == 8:
            text = SYMBOL_DUMPS[i % len(SYMBOL_DUMPS)]
        elif bucket == 9:
            text = REPETITION_LOOPS[i % len(REPETITION_LOOPS)]
        else:
            text = _make_dirty_prose(i)

        records.append({
            "id": f"doc_{i}",
            "source": SOURCES[i % len(SOURCES)],
            "text": text,
        })

    # Inject ~10% exact duplicates (preserving total document count == num_docs)
    for d in range(dup_count):
        template = dict(random.choice(records[:base_count]))
        template["id"] = f"doc_{base_count + d}"
        records.append(template)

    random.shuffle(records)

    with open(filename, "w", encoding="utf-8", newline="\n") as f:
        if fmt == "txt":
            f.write("\n<|endoftext|>\n".join(rec["text"] for rec in records) + "\n")
        else:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    elapsed = round(time.time() - start_time, 2)
    print(f"Generated {len(records)} total documents ({dup_count} injected duplicates) in {elapsed}s.")
    print(f"File saved to: {filename}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate realistic dirty text/JSONL benchmarks for DaeMon")
    parser.add_argument("--docs", type=int, default=5000, help="Total number of documents to generate")
    parser.add_argument("--output", type=str, default="dirty_benchmark_corpus.jsonl", help="Output JSONL/TXT path")
    parser.add_argument("--format", choices=["jsonl", "txt"], default="jsonl", help="Output corpus format")
    args = parser.parse_args()

    generate_dirty_text(args.output, num_docs=args.docs, fmt=args.format)
