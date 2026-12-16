"""Source-preserving numeric normalization shared by claims and evidence.

Classification is deliberately conservative: a period is recognized from syntax,
never merely because its value looks like a year. Semantic verification still
establishes the rule and subject to which a quantity applies.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import regex

QuantityKind = Literal["money", "rate", "period", "locator", "count", "duration", "number"]
_SCALES = {
    "hundred": 100,
    "thousand": 1000,
    "million": 1000000,
    "billion": 1000000000,
    "lakh": 100000,
    "lac": 100000,
    "crore": 10000000,
    "শত": 100,
    "হাজার": 1000,
    "লাখ": 100000,
    "লক্ষ": 100000,
    "কোটি": 10000000,
}
# Keep grouping and token boundaries identical for extraction and arithmetic.
# Western 1,234.56, Indian 1,23,456.78, and plain 1234.56 are valid;
# a partial suffix of a grouped number is never a separate operand.
_NUMBER_BODY = (
    r"(?:\d{1,2}(?:[,٬]\d{2})+[,٬]\d{3}|\d{1,3}(?:[,٬]\d{3})+|\d+)"
    r"(?:\.\d+)?"
)
NUMBER_TOKEN = rf"(?<![\p{{L}}\p{{N}}_,٬.]){_NUMBER_BODY}(?![\p{{N}}_]|[,٬.]\d|[,٬]{{2,}}\d)"
_NUMBER = regex.compile(
    rf"(?P<number>{NUMBER_TOKEN})"
    r"(?:(?:\s*\(\s*(?P<spelling>[\p{L}\p{M} -]{1,40})\s*\))?\s*"
    r"(?P<scale>" + "|".join(_SCALES) + r")(?![\p{L}\p{M}]))?",
    regex.I,
)
_CURRENCY = r"(?:\b(?:BDT|Tk|taka|USD|EUR|GBP)\b\.?|[৳$€£]|টাকা(?:র)?)"
_DURATION = regex.compile(
    r"\s*(?:(?P<english>days?|months?|years?|hours?)|(?P<bangla>দিন|মাস|বছর)(?:ের)?)\b",
    regex.I,
)
_MONEY_CUE = regex.compile(
    (
        "\\b(?:amount|fee|fine|penalty|payable|rebate|t"
        "ax|income|investment|salary|threshold|limit|c"
        "ap|price|cost|value|currency)\\b|টাকা|আয়|আয়|ক"
        "র(?:ের)?\\b|রেয়াত|রেয়াত|সীমা|মূল্য|জরিমানা"
    ),
    regex.I,
)


@dataclass(frozen=True, slots=True)
class Quantity:
    kind: QuantityKind
    value: Decimal
    raw: str
    start: int
    end: int
    role: str | None = None
    explicit_currency: bool = False
    unit: str | None = None


def _currency_unit(currency: str) -> str:
    return {
        "bdt": "BDT",
        "tk": "BDT",
        "taka": "BDT",
        "৳": "BDT",
        "টাকা": "BDT",
        "টাকার": "BDT",
        "usd": "USD",
        "$": "USD",
        "eur": "EUR",
        "€": "EUR",
        "gbp": "GBP",
        "£": "GBP",
    }.get(currency.strip().rstrip(".").casefold(), "money:unspecified")


def column_currency(text: str, offset: int) -> str | None:
    """Only inherit a unit from the same column of a contiguous pipe table."""
    lines = text[:offset].split("\n")
    column = lines.pop().count("|")
    width = column + text[offset:].partition("\n")[0].count("|")
    if not width:
        return None
    for line in reversed(lines):
        cells = line.split("|")
        if len(cells) != width + 1:
            break
        cell = cells[column]
        if regex.search(r"\d", cell):
            continue
        units = {_currency_unit(x) for x in regex.findall(_CURRENCY, cell, regex.I)}
        if units:
            return next(iter(units)) if len(units) == 1 else None
    return None


def normalize_quantities(text: str, *, wrapped_currency: bool = False) -> tuple[Quantity, ...]:
    """Return exact original spans, decimal values and locally established roles."""
    # Digit folding and Markdown masking preserve character offsets.
    folded = "".join(str(int(c)) if c.isdecimal() else c for c in text)
    # Intraword underscores belong to identifiers, not Markdown emphasis.
    folded = regex.sub(r"(?<!\w)_+|_+(?!\w)|[*`]", lambda m: " " * len(m[0]), folded)
    if wrapped_currency:
        folded = regex.sub(
            rf"(?<={_CURRENCY})[^\S\n]*\n\s*(?=\d)",
            lambda match: " " * len(match.group()),
            folded,
            flags=regex.I,
        )
    # Recognize the complete period before classifying either endpoint. Currency
    # in the next table cell/line must never turn the short endpoint into money.
    period_spans = [
        (m.start(), m.end())
        for m in regex.finditer(
            ("(?<!\\d)(?:18|19|20|21)\\d{2}\\s*[-\\u2013\\u2014/]\\s*\\d{2,4}(?!\\d)"), folded
        )
    ]
    dates = [
        m.span()
        for m in regex.finditer(
            r"(?<!\d)(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{4})(?!\d)",
            folded,
        )
    ]
    quantities = []
    for match in _NUMBER.finditer(folded):
        # Do not truncate unsupported suffixes or scientific notation into operands.
        if regex.match(r"[\p{L}\p{M}]", folded[match.end() :]) and not regex.match(
            r"(?:টাকা(?:র)?|দিন|মাস|বছর|জন(?:ই|কে|ের|ও)?|শতাংশ|শে)\b", folded[match.end() :]
        ):
            continue
        if any(start <= match.start() < end for start, end in dates):
            continue
        token_start = match.start()
        prefix = folded[:token_start]
        # Accounting parentheses can negate the amount on either side of
        # a currency marker. Never turn an ambiguous sign into a positive scalar.
        if regex.search(r"\(\s*(?:" + _CURRENCY + r")?\s*$", prefix, regex.I) and regex.match(
            r"\s*(?:" + _CURRENCY + r"|%)?\s*\)", folded[match.end() :], regex.I
        ):
            continue
        sign = 1
        if not any(start <= token_start < end for start, end in period_spans):
            signed = regex.search(r"([+\-\u2212])\s*$", prefix)
            if signed:
                if regex.search(r"\d[eE]$", prefix[: signed.start()]):
                    continue
                if signed.end() - signed.start() != 1 or regex.search(
                    r"[\d+\-\u2212\u2013\u2014]\s*$", prefix[: signed.start()]
                ):
                    continue
                sign = 1 if signed[1] == "+" else -1
                token_start = signed.start()
            elif regex.search(
                r"[\u2013\u2014]\s*$|[+\-\u2212]\s*" + _CURRENCY + r"\s*$", prefix, regex.I
            ):
                continue
            if regex.match(r"\s*[\-\u2013\u2014\u2212]\s*\d", folded[match.end() :]):
                continue

        line_start = (
            max(folded.rfind("\n", 0, match.start()), folded.rfind("|", 0, match.start())) + 1
        )
        endings = [p for token in ("\n", "|") if (p := folded.find(token, match.end())) >= 0]
        line_end = min(endings, default=len(folded))
        before = folded[max(line_start, token_start - 65) : token_start]
        after = folded[match.end() : min(line_end, match.end() + 45)]
        value = Decimal(match["number"].replace(",", "").replace("٬", ""))
        if (
            match["spelling"]
            and _parenthetical_number_value(match["spelling"], _NUMBER_WORDS) != value
        ):
            continue
        value *= sign * _SCALES.get((match["scale"] or "").casefold(), 1)
        marker = regex.search(_CURRENCY + r"\s*$", before, regex.I) or regex.match(
            r"\s*" + _CURRENCY, after, regex.I
        )
        # Documents often spell out the amount and its unit in parentheses.
        if not marker and (words := regex.match(r"\s*\(([^()\d|]{1,80})\)", folded[match.end() :])):
            marker = regex.search(_CURRENCY, words[1], regex.I)
        explicit = bool(marker)
        kind: QuantityKind = "number"
        role = None
        in_period = any(
            start <= match.start() and match.end() <= end for start, end in period_spans
        )
        if in_period:
            kind = "period"
            explicit = False
        elif explicit:
            kind = "money"
        elif regex.search(
            ("(?:§+|sections?|articles?|chapters?|s\\.|ধারা|অনুচ্ছেদ)\\s*$"), before, regex.I
        ):
            kind = "locator"
        elif regex.match(r"\s*(?:%|percent\b|শতাংশ)", after, regex.I):
            kind = "rate"
        elif _DURATION.match(after):
            kind = "duration"
        elif regex.match(
            r"\s*(?:people|persons?|employees?|workers?|taxpayers?|জন(?:ই|কে|ের|ও)?)\b",
            after,
            regex.I,
        ):
            kind = "count"
        elif (
            regex.search(
                (
                    "(?:\\b(?:AY|FY|year|period|Act|Ordinance|Rules|Regulatio"
                    "ns|Code)|করবর্ষ|অর্থবছর)\\s*[,.:]?\\s*$"
                ),
                before,
                regex.I,
            )
            or (
                1900 <= value <= 2200
                and regex.search(r"\b(?:in|for|during|from|through|until)\s*$", before, regex.I)
            )
            or (1900 <= value <= 2200 and regex.match(r"\s*[-\u2013\u2014/]\s*\d{2,4}\b", after))
            or regex.search(r"\b(?:18|19|20|21)\d{2}\s*[-\u2013\u2014/]\s*$", before)
        ):
            kind = "period"
        elif not match["scale"] and (
            regex.search(
                r"\b(?:age|aged)\s*(?:is|:)?\s*$|ব[য়য়]+স\s*[:ঃ]?\s*$|"
                r"\b(?:male|female|man|woman)\s*,\s*$|(?:নারী|পুরুষ)\s*,\s*$",
                before,
                regex.I,
            )
            or regex.match(r"[-\s]*(?:years?[- ]old\b|বছর\s*ব[য়য়]+সী)", after, regex.I)
        ):
            role = "age"
        elif _MONEY_CUE.search(before + after):
            kind = "money"
        if kind == "money":
            before = regex.split(r"(?<!\bTk)[.!?।;]|\b(?:and|but|or)\b", before, flags=regex.I)[-1]
            cues = list(_MONEY_CUE.finditer(before))
            # A currency marker is a unit, not the subject of the amount.
            role = next(
                (
                    cue.group().casefold()
                    for cue in reversed(cues)
                    if cue.group().casefold() not in {"টাকা", "currency"}
                ),
                None,
            )
            # A basis belongs to the adjacent amount, never across a
            # conjunction or another number. Accept both prefix and suffix.
            basis = r"(\b(?:gross|taxable|withheld|credit)\b|মোট|করযোগ্য|কর্তিত|কেটে রাখা)"
            prefix_role = regex.search(
                basis
                + r"(?:\s+(?:income|salary|amount|of|is|was|tax))*\s*[:=]?\s*"
                + _CURRENCY
                + r"?\s*$",
                before,
                regex.I,
            )
            suffix_role = regex.match(
                r"\s*(?:"
                + _CURRENCY
                + r"\s*)?(?:(?:is|was|already|in|as|fully|my|our)\s+)*"
                + basis,
                after,
                regex.I,
            )
            if marker_role := prefix_role or suffix_role:
                role = marker_role[1].casefold()
                role = {
                    "মোট": "gross",
                    "করযোগ্য": "taxable",
                    "কর্তিত": "credit",
                    "কেটে রাখা": "credit",
                    "withheld": "credit",
                }.get(role, role)
            elif regex.search(
                r"\bdeducted\s*(?:" + _CURRENCY + r")?\s*$", before, regex.I
            ) and regex.match(r"\s*(?:(?:in|as|for)\s+)?tax\b", after, regex.I):
                role = "credit"
        if kind in {"number", "duration"} and (
            regex.search(r"\b(?:age|aged)\s*$|ব[য়য়]+স\s*$", before, regex.I)
            or regex.match(r"\s*(?:years? (?:old|of age)\b|বছর ব[য়য়]+সী?)", after, regex.I)
        ):
            role = "age"
        unit = None
        if kind == "money":
            unit = _currency_unit(marker.group()) if marker else "money:unspecified"
        elif kind == "duration":
            marker = _DURATION.match(after)
            assert marker is not None
            token = (marker["english"] or marker["bangla"]).casefold()
            unit = {"দিন": "day", "মাস": "month", "বছর": "year"}.get(token, token.rstrip("s"))
        elif kind == "rate":
            unit = "ratio"
        elif kind == "count":
            unit = "count:person"
        elif kind == "number":
            unit = "year" if role == "age" else "scalar"
        quantities.append(
            Quantity(
                kind,
                value,
                text[token_start : match.end()],
                token_start,
                match.end(),
                role,
                explicit,
                unit,
            )
        )
    return tuple(quantities)


def money_values(text: str, *, allow_untyped: bool = False) -> set[Decimal]:
    """Numeric monetary values; callers may retain untyped scenario operands."""
    return {
        item.value
        for item in normalize_quantities(text)
        if (item.kind == "money" and (item.explicit_currency or item.value >= 100))
        or (allow_untyped and item.kind == "number" and item.value >= 100)
    }


def _build_number_words() -> dict[str, int]:
    # Index each spelling once. The position is the number in both languages.
    names = (
        ("zero", "শূন্য"),
        ("one", "এক"),
        ("two", "দুই"),
        ("three", "তিন"),
        ("four", "চার"),
        ("five", "পাঁচ"),
        ("six", "ছয়", "ছয়"),
        ("seven", "সাত"),
        ("eight", "আট"),
        ("nine", "নয়", "নয়"),
        ("ten", "দশ"),
        ("eleven", "এগারো"),
        ("twelve", "বারো", "বার"),
        ("thirteen", "তেরো"),
        ("fourteen", "চৌদ্দ"),
        ("fifteen", "পনের", "পনেরো"),
        ("sixteen", "ষোল", "ষোলো"),
        ("seventeen", "সতেরো"),
        ("eighteen", "আঠারো", "আঠার"),
        ("nineteen", "উনিশ"),
    )
    tens = (
        ("twenty", "বিশ"),
        ("thirty", "ত্রিশ"),
        ("forty", "চল্লিশ"),
        ("fifty", "পঞ্চাশ"),
        ("sixty", "ষাট"),
        ("seventy", "সত্তর"),
        ("eighty", "আশি"),
        ("ninety", "নব্বই"),
    )
    words = {word: n for n, spellings in enumerate(names) for word in spellings}
    words.update({"একুশ": 21, "আটাশ": 28, "আঠাশ": 28, "পঁয়তাল্লিশ": 45})
    for n, (english, bengali) in enumerate(tens, 2):
        words[english] = words[bengali] = 10 * n
        for digit, (one, *_) in enumerate(names[1:10], 1):
            words[f"{english} {one}"] = words[f"{english}-{one}"] = 10 * n + digit
    return words


_NUMBER_WORDS = _build_number_words()


def _quantity_number_words() -> dict[str, int]:
    return _NUMBER_WORDS.copy()


def _parenthetical_number_value(spelling: str, words: dict[str, int]) -> Decimal | None:
    """Parse a complete integer or digit-spelled decimal inside source parentheses."""
    normalized = spelling.strip().casefold()
    if normalized in words:
        return Decimal(words[normalized])
    parts = regex.split(r"\s+(?:decimal|point|দশমিক)\s+", normalized)
    if len(parts) != 2 or parts[0] not in words:
        return None
    fraction = parts[1].split()
    if not fraction or any(word not in words or not 0 <= words[word] <= 9 for word in fraction):
        return None
    return Decimal(f"{words[parts[0]]}.{''.join(str(words[word]) for word in fraction)}")


def calculation_quantities(text: str) -> tuple[Quantity, ...]:
    """Retain exact divisors and explicit nil table cells in reviewed calculation proof."""
    quantities = list(normalize_quantities(text, wrapped_currency=True))
    divisors = {
        "half": 2,
        "third": 3,
        "quarter": 4,
        "fourth": 4,
        "fifth": 5,
        "tenth": 10,
        "অর্ধেক": 2,
        "দ্বিতীয়াংশ": 2,
        "দ্বিতীয়াংশ": 2,
        "তৃতীয়াংশ": 3,
        "তৃতীয়াংশ": 3,
        "চতুর্থাংশ": 4,
        "পঞ্চমাংশ": 5,
        "দশমাংশ": 10,
    }
    for match in regex.finditer(
        r"\b(?:(?:one[-\s\u2010\u2011]+|এক[-\s\u2010\u2011]*)"
        r"(?P<word>\L<words>)\b|(?P<half>অর্ধেক)\b"
        r"|(?<!/)[1১]\s*/\s*(?P<number>[২-৯2-9]|10|১০)(?![\d/]))",
        text,
        regex.I,
        words=divisors,
    ):
        word = match["word"] or match["half"]
        quantities.append(
            Quantity(
                "number",
                Decimal(divisors[word.casefold()] if word else match["number"]),
                match.group(),
                match.start(),
                match.end(),
                role="divisor",
                unit="scalar",
            )
        )
    for match in regex.finditer(
        r"(?m)(?:\|\s*|[ \t]+)(nil|zero|শূন্য)[ \t]*(?:\|[ \t]*)?$", text, regex.I
    ):
        quantities.append(
            Quantity("rate", Decimal(0), match[1], match.start(1), match.end(1), unit="ratio")
        )
    return tuple(sorted(quantities, key=lambda q: q.start))
