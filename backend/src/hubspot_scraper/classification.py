"""Classify discovered articles into the configured main topics."""

import sys
from collections import Counter, defaultdict

from .config import INFERENCE_MIN_LEAD, UNLABELLED_PROMPT_THRESHOLD
from .models import Article, Classification


def _primary_topic(categories: set[str], slug_votes: Counter) -> str:
    """Pick one main topic for an article that carries several.

    Preferring the category its URL slug usually belongs to keeps every article
    under a given slug in the same folder, so a product's articles stay
    together instead of scattering across categories by accident of labelling.
    Alphabetical order breaks a genuine tie, only so the result is stable.
    """
    ranked = [(count, cat) for cat, count in slug_votes.items() if cat in categories]
    if ranked:
        return max(ranked, key=lambda pair: (pair[0], pair[1]))[1]
    return sorted(categories)[0]


def classify(articles: list[Article], main_topics: list[str]) -> Classification:
    """Give every article one primary topic from the 12, where possible.

    Articles HubSpot labelled keep their own category. The rest inherit one
    from their URL slug when the labelled articles sharing that slug agree
    strongly enough; otherwise they are left unmappable for the caller to drop.
    """
    valid = set(main_topics)

    # Vote table built only from articles HubSpot itself labelled, so inference
    # never compounds on inference.
    slug_votes: dict[str, Counter] = defaultdict(Counter)
    for article in articles:
        for category in article.categories & valid:
            slug_votes[article.slug][category] += 1

    labelled: list[Article] = []
    inferred: list[Article] = []
    unmappable: list[Article] = []

    for article in articles:
        own = article.categories & valid

        if own:
            article.primary_topic = _primary_topic(own, slug_votes[article.slug])
            article.topic_source = "hubspot"
            labelled.append(article)
            continue

        votes = slug_votes.get(article.slug)
        if votes:
            ranked = votes.most_common(2)
            category, count = ranked[0]
            runner_up = ranked[1][1] if len(ranked) > 1 else 0

            if count - runner_up >= INFERENCE_MIN_LEAD:
                article.primary_topic = category
                article.topic_source = "inferred"
                inferred.append(article)
                continue

        unmappable.append(article)

    return Classification(labelled=labelled, inferred=inferred, unmappable=unmappable)


def report_classification(result: Classification) -> None:
    print("\nClassifying into main topics...")
    print(f"  labelled by HubSpot   {len(result.labelled)}")
    print(f"  inferred from slug    {len(result.inferred)}")
    print(f"  unmappable            {len(result.unmappable)}")

    if result.inferred:
        votes = Counter((a.slug, a.primary_topic) for a in result.inferred)
        print("\n  inference targets (slug -> topic, articles):")
        for (slug, topic), count in votes.most_common(10):
            print(f"    {slug:28} -> {topic:20} {count}")
        if len(votes) > 10:
            print(f"    ... and {len(votes) - 10} more slugs")

    if result.unmappable:
        print("\n  unmappable (dropped, never guessed):")
        for article in sorted(result.unmappable, key=lambda a: a.url)[:10]:
            print(f"    {article.url}")
        if len(result.unmappable) > 10:
            print(f"    ... and {len(result.unmappable) - 10} more")


def resolve_unlabelled(result: Classification, choice: str) -> str:
    """Decide what to do with articles HubSpot never labelled.

    Returns "infer" or "skip". Prompts only when the unlabelled share crosses
    UNLABELLED_PROMPT_THRESHOLD and the caller did not already decide. A
    non-interactive run with too many unlabelled articles stops rather than
    picking for you.
    """
    if choice in ("infer", "skip"):
        return choice

    share = result.unlabelled_share
    rescuable = len(result.inferred)

    if share <= UNLABELLED_PROMPT_THRESHOLD:
        print(
            f"\n  {share:.1%} unlabelled, at or under the "
            f"{UNLABELLED_PROMPT_THRESHOLD:.0%} threshold: inferring without asking."
        )
        return "infer"

    print(
        f"\n  {share:.1%} of discovered articles carry no main topic, over the "
        f"{UNLABELLED_PROMPT_THRESHOLD:.0%} threshold."
    )
    print(f"  {rescuable} of them can inherit a topic from their URL slug.")
    print(f"  {len(result.unmappable)} cannot, and are dropped either way.")

    if not sys.stdin.isatty():
        raise SystemExit(
            "\nRefusing to decide this in a non-interactive run.\n"
            "Re-run with --unlabelled infer (keep them, marked inferred) "
            "or --unlabelled skip (drop them)."
        )

    while True:
        answer = input("\n  [i]nfer and keep, or [s]kip them? ").strip().lower()
        if answer in ("i", "infer"):
            return "infer"
        if answer in ("s", "skip"):
            return "skip"
        print("  Please answer 'i' or 's'.")
