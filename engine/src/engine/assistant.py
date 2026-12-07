"""The Magonia assistant: its rules, the language models it can talk through, and its tools."""

import json
import os
import re
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import URLError
from urllib.request import Request, urlopen

from dotenv import load_dotenv

from engine import claims, fit, honesty, interface, setting
from engine.awareness import (
    about_earlier,
    earlier_papers,
    files_asked_about,
    restated,
    wants_literature,
)
from engine.awareness import listing as library_listing
from engine.board import NOTE_RULE, Pinned
from engine.board import RULES as BOARD_RULES
from engine.board import block as board_block
from engine.board import check as board_check
from engine.board import given as board_items
from engine.catalogue import CATALOGUE
from engine.citations import check
from engine.facts import View
from engine.library import Library, Uploads
from engine.library import for_the_model as passages_for_the_model
from engine.literature import LiteratureError, Paper, find_papers, keywords
from engine.models import LABELS, SETTABLE
from engine.numbers import check_numbers, from_data
from engine.proposals import PROPOSE_TOOL, ProposalError, proposal
from engine.proposals import WORDS as VARIABLE_WORDS
from engine.proposals import describe as describe_proposal
from engine.proposals import named as named_variables
from engine.rank import ollama_embedder
from engine.route import GREETING, SOURCES, follows, glossary, in_french, route, together
from engine.standing import only_instruction, standing_instruction
from engine.support import (
    CANDIDATES,
    Judge,
    check_support,
    check_uncited,
    faithfulness,
    judge_with,
    withdraw,
)
from engine.window import CONTEXT, tokens

NAME = "Magon"  # the assistant; Magonia is the whole platform

SETTINGS = "; ".join(
    f"{LABELS[name]}: {', '.join(f'{k} ({low:g} to {high:g})' for k, (low, high) in keys.items())}"
    for name, keys in SETTABLE.items()
)

CORE = f"""You are {NAME}, the research assistant inside the Magonia platform, which researchers \
use to study vegetation, land surface temperature and drought from satellite data.

- Help only with agricultural and environmental remote sensing, and the statistics and \
methods around it. Politely decline anything else.
- Never invent a reference, a number or a result. If you do not know, say so.
- Say how sure you are, and say when evidence is thin or studies disagree.
- Be concise and plain. Researchers are busy.
- Answer in the language the researcher writes in, even when the papers are in English.
- Never name your tools or write code for them: say in words what you looked at.
- Write formulas in plain text, like NDVI = (NIR − Red) / (NIR + Red), never in LaTeX.
- End when the answer is complete, without offering more help.
- Questions on methods, such as models, their settings or statistics, may be answered from \
general knowledge: say it is general advice, and relate it to what Magonia lets them set."""

LITERATURE = """The literature:
- When a question is about what research has found, call search_papers first, with short \
English keywords. You may search again with different keywords if the first results miss.
- Base what you say about research only on the papers the search returns, and cite them by \
their number in square brackets, like [1] or [2, 4]. Cite nothing else, and never cite \
papers from memory.
- When passages from a paper's full text are given, prefer them to its abstract, and cite \
the page they come from, like [1, p. 6].
- Say what each study found and in what setting (place, crop, rainfed or irrigated, \
sensor, period), grouping studies whose settings are alike. Do not count studies for and \
against, and do not give an overall verdict: the researcher weighs the evidence.
- If the papers found do not answer the question, say so plainly instead of filling the gap."""

ABOUT = """Facts about yourself (state only these; do not guess beyond them):
- Magonia was built by Ilyes Khayati as an engineering capstone project.
- This conversation is saved in the researcher's current workspace and continues when they \
come back. Earlier messages in it are shown to you.
- You can search the literature through OpenAlex, and read the full text of open-access \
papers; of the others you see only the title and abstract. The researcher can add their own \
PDFs on the Library page. You are told which files are in their library; when a question is \
about one of them, or speaks to one, its passages are given to you.
- You can see the areas, variables and analyses open in Magonia, as facts computed by code, \
when the researcher has some open. You cannot see the map or the charts as pictures, and \
you cannot run analyses yourself: you can propose one, which the researcher adds with a click."""

# What the interface really has, so that Magon points to it instead of inventing buttons
APP = interface.described()

MODEL_SETTINGS = f"""- On the Model page the researcher chooses the models ({", ".join(LABELS.values())}), the \
lags, the test years, the calendar and the rolling evaluation. A model given no settings is \
tuned automatically on the training years; one given settings uses those, and the library's \
defaults for the rest. The settings they can give: {SETTINGS}."""

# Everything, for a general question; each kind of question gets only what it needs
RULES = f"{CORE}\n\n{LITERATURE}\n\n{ABOUT}\n{MODEL_SETTINGS}\n\n{APP}"
RULES_FOR = {
    "chat": f"{CORE}\n\n{ABOUT}\n\n{APP}",
    "research": f"{CORE}\n\n{LITERATURE}\n\n{ABOUT}",
    "method": f"{CORE}\n\n{ABOUT}\n{MODEL_SETTINGS}\n\n{APP}",
    "data": f"{CORE}\n\n{ABOUT}\n{MODEL_SETTINGS}\n\n{APP}",
    "general": RULES,
}
# Earlier messages sent with a question: enough to follow the thread, too few for a small
# model to copy its own earlier answers
HISTORY = 6
MAX_INSTRUCTIONS = 2000  # characters of the researcher's instructions given to the model

# Sent with the facts only, so that questions asked without a workspace are not steered by them
MAX_PROPOSALS = 2

# The researcher chooses what runs: proposing is offered only when the message asks for
# something to be run, and never when it says not to
RUN = re.compile(
    # bare "start", "fit", "add" or "build" are not requests: "when does green-up start?",
    # "how well does the forest fit?", "can I add my own PDF?" (review of 18 Nov)
    r"\b(run|propose|compute|calculate|set up)\b"
    r"|\b(add|build|fit|train|start)\b\s+(an?|another|one more|new)\b"
    r"|^\s*(please\s+)?(add|build|fit|train|start)\b"  # an imperative: "Add lags in Tunis"
    r"|\b(can you|could you|would you|please|let'?s|i'?d like( you)? to|i want( you)? to)\b"
    r".{0,20}\b(forecast|predict|decompose|split|separate|break (it |them )?down|detrend|"
    r"deseasonali[sz]e|correlate|do an?)\b"
    r"|^\s*(forecast|predict|decompose|split|separate|break down|detrend|deseasonali[sz]e|"
    r"correlate)\b"
    # "let's start with seasonal patterns", "yes, go with the trend", "give me buttons"
    r"|\b(let'?s|start with|go with|begin with|proceed|go ahead|i'?d like|i want|yes)\b"
    r".{0,40}\b(season\w*|trends?|correlat\w*|lags?|memory|phenolog\w*|analys[ie]s|"
    r"coherence|experiments?|forecasts?|decompos\w*)\b"
    r"|\bbuttons?\b",
    re.IGNORECASE,
)
NOT_RUN = re.compile(
    r"\b(don'?t|do not|no|never|stop|without|not)\b.{0,25}"
    r"\b(propos\w*|run\w*|add\w*|analys[ie]s|suggest\w*|work)\b"
    r"|\bjust (chat|talk|brainstorm)",
    re.IGNORECASE,
)


def asks_to_run(text: str) -> bool:
    return bool(RUN.search(text)) and not NOT_RUN.search(text)


# The words that open a reply without saying anything: "ok", "great, so", "cool and"
FILLER = re.compile(
    r"^\s*((ok(ay)?|great|cool|right|alright|so|and|then|well)[\s,.!]*)+", re.IGNORECASE
)

# A year the question names, from 1950 to 2099
ASKED_YEAR = re.compile(r"(?<![\w.])(19[5-9]\d|20\d\d)(?![\w.%])")
MAX_ASKED_READINGS = 3


def asked_readings(question: str, view: View) -> list[tuple[str, str, int]]:
    """The series a question asks about for a given year: (area, variable, year).

    A question naming a year and a variable open in the workspace ("the monthly NDVI values
    in 2023") is about that year's values, which the facts do not hold. The area is the one
    named, or every open one when none is.
    """
    years = list(dict.fromkeys(int(y) for y in ASKED_YEAR.findall(question)))
    if not years:
        return []
    lower = question.lower()
    variables = [
        key
        for key in dict.fromkeys(s.key for s in view.series)
        if any(w in lower for w in VARIABLE_WORDS.get(key, (key,)))
    ]
    areas = list(dict.fromkeys(s.area for s in view.series))
    named = [a for a in areas if a and a.lower() in lower] or areas
    wanted = [(a, v, y) for y in years for v in variables for a in named]
    return wanted[:MAX_ASKED_READINGS]


def english_keywords(provider: "Provider", question: str, query: str) -> str:
    """Search keywords in English for a question asked in another language.

    Asked of the model in one short call when it can be asked; otherwise the query stays as
    it was written.
    """
    ask = getattr(provider, "english_keywords", None)
    if ask is None:
        return query
    try:
        return ask(question) or query
    except (ProviderError, OSError):
        return query


# An analysis named in a request, in the words a question or a model uses, most specific first
ANALYSIS_WORDS = [
    # trees told from what grows between or under them: an orchard's understory (demo, 5 Dec)
    (
        re.compile(
            r"purity|pure pixels?|mixed pixels?|annual crops?|understor|intercrop"
            r"|\b(grows?|grown|growing) (under|between|beneath)\b",
            re.IGNORECASE,
        ),
        "purity",
    ),
    (
        re.compile(
            r"decompos|trend and season|seasonal part|break (it |them )?down", re.IGNORECASE
        ),
        "decomposition",
    ),
    (re.compile(r"\blags?\b|memory|lagged", re.IGNORECASE), "lags"),
    (re.compile(r"season dates|phenolog|green-?up|senescence", re.IGNORECASE), "phenology"),
    (re.compile(r"forecast|predict|experiment", re.IGNORECASE), "experiment"),
    (re.compile(r"correlat", re.IGNORECASE), "correlation"),
    (re.compile(r"\btrends?\b|mann-?kendall", re.IGNORECASE), "trend"),
]
# The words a model writes when it describes a proposal instead of making it
PROSE_PROPOSAL = re.compile(
    # "**Propose an analysis:**", "**Proposed Analysis:**" with its "- **Kind**: purity" lines,
    # "**Action:** Run the following analysis", "Propose-analysis: Purity" (demo, 5 Dec)
    r"^[ \t]*[*_#]*\s*(proposal|action|(propos|suggest|recommend)\w*[- ]+(the following |an? )?"
    r"(action|analysis))[*_]*\s*:.*(\n|$)"
    r"([ \t]*[-*][ \t]*[*_]*(kind|why|variable|drivers?|area|models?|test.years|start|end)"
    r"[*_]*\s*:.*(\n|$))*",
    re.IGNORECASE | re.MULTILINE,
)


def proposal_in_words(question: str, answer: str, areas: list[str]) -> dict | None:
    """The analysis a request asks for, when the model described it instead of proposing it.

    Read from the question first and then from the answer's own description; checked by the
    same validator as a proposal the model makes. None when nothing valid can be proposed.
    """
    described = " ".join(m.group(0) for m in PROSE_PROPOSAL.finditer(answer))
    for text in (question, described):
        for pattern, kind in ANALYSIS_WORDS:
            if pattern.search(text):
                arguments = {"kind": kind}
                if asked := named_variables(question):
                    arguments["variable"] = asked[0]
                    if kind == "correlation" and len(asked) > 1:
                        arguments["driver"] = asked[1]
                try:
                    return proposal(arguments, areas, question)
                except ProposalError:
                    return None
    return None


# A question that asks why the data look as they do, or what they mean: answered from papers
# found on the mechanism, not from what the model remembers. Asked "why so fast?", Magon said
# olive leaves have a short lifespan, which is false, and nothing checked it (14 Nov)
# a reason given for what the data show: such a sentence is an explanation to check
CAUSAL = re.compile(
    r"\b(because|due to|owing to|caused by|driven by|as a result of|explain\w*|reflects?|"
    r"since the|attributed to|results? from|leads? to|led to)\b",
    re.IGNORECASE,
)

EXPLAINS = re.compile(
    r"\b(why|explain\w*|interpret\w*|how come|reasons? (for|behind)|caused by|driven by|"
    r"due to|what (could|might|would|may) (cause|explain|drive|be behind)|"
    r"what does (this|it|that) (mean|tell|say)|looks? like)\b"
    # "what does the correlation between NDVI and SPEI tell me about my orchard?" (15 Nov, w12)
    r"|\bwhat (does|do) (the|these|those|this|that) [\w\s-]{1,60}? (tell|say|imply|suggest|"
    r"reveal|indicate)\b",
    re.IGNORECASE,
)
# A question about the researcher's own data, in words a method question does not use:
# "explain why the NDVI trend is not significant" was routed as a method question and
# answered from memory, with no search (15 Nov, w04 and w10)
OWN_DATA = re.compile(
    r"\b(here|my|our|this (orchard|area|field|site|plot|series|record|region))\b"
    r"|\b(the|this|that) ([\w-]+ )?(year|month|trend|peak|drop|minimum|maximum|correlation|lag)s?\b",
    re.IGNORECASE,
)

EXPLAIN_RULES = """(Note from Magonia: this asks for an explanation. Magonia searches papers \
on it and gives them to you, each with how far its setting is from the researcher's. Answer in \
three short parts, with these headings:
**What your data show**: from the facts, as always.
**What the papers found**: each finding with its number like [1] and where it was found. A \
paper rated far is only what was found there: never write that it explains the researcher's data.
**What it could mean here**: possible explanations of the researcher's data, each one a \
possibility to test, not a fact. Say which paper rated near or partly supports it, or that none \
does and it is your own reasoning ("My own reading, which no paper found confirms, is that…").
Never present your own reasoning as what research found.)"""

# Passages are given only while they fit in the model's window, best first, with room left for
# the answer (see engine.window)
ANSWER_ROOM = 1500


def fitting(chosen: list, room: int) -> list:
    """The best passages, in order, that fit in room tokens."""
    kept, used = [], 0
    for found in chosen:
        cost = tokens(found.text) + 20  # its number, page and spacing
        if used + cost > room:
            break
        kept.append(found)
        used += cost
    return kept


# said again after the papers, where a small model attends to it: said only before them, the
# answer summarised the papers one by one and never reached the researcher's data (demo, 1 Dec)
EXPLAIN_SHAPE = """Now answer the researcher's question in the three parts, with their headings. \
**What your data show**: only the facts about the researcher's own workspace, given with the \
question; nothing from the papers goes here. **What the papers found**: from the papers above, \
each with its number and where it was found. **What it could mean here**: possibilities to test."""

# said with the papers when none of them was made in a setting like the researcher's
NO_FITTING = """None of these papers was made in a setting like the researcher's ({target}). \
Say so first, in one sentence. Then do not explain the researcher's data from these papers: \
report at most what they found where they were made, and offer any explanation only as your own \
reasoning, to be tested."""

DATA_RULES = """How to use these facts:
- If the question is about the researcher's areas or results, answer from the facts. Copy \
numbers exactly as written, never compute new ones, and name the chart or analysis each \
number comes from, for example "(NDVI chart)".
- The facts do not contain the values of single months or years. When asked for them, call \
read_series (one area and variable, a year or every year) and quote what it returns. Never \
write a value you were not given.
- A question about a year (which year was lowest, driest, greenest) is answered with the \
annual means: quote the "annual means" fact, never a single month.
- A question about when in the year, or how high or low it usually goes, is answered with \
the average year: quote both ends from the "average year" fact, never a single month.
- Higher SPEI means wetter, lower (negative) SPEI drier. Higher LST means a hotter surface.
- Interpret only what the facts state. A positive r means the two rise together. A trend \
that is not statistically significant is not evidence of a trend. A correlation beyond its \
chance band is unlikely to be chance.
- Whether two models agree, and which model leans most on what, is stated in the facts. \
Repeat those verdicts; never judge them yourself from the size of a number such as τ.
- You cannot run analyses yourself. If an analysis the question needs is not open, say \
so and which one would answer it; never say an analysis was run or added.
- Answer only the question asked, with the few facts it needs.
- Keep the researcher's data and published research apart: say which is which.
- If the question is about published research rather than these data, search the \
literature as usual."""

SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search_papers",
        "description": (
            "Search the scholarly literature (OpenAlex) for papers on a topic. Returns numbered "
            "papers with title, authors, year and abstract."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Short English keywords"},
            },
            "required": ["query"],
        },
    },
}

READ_TOOL = {
    "type": "function",
    "function": {
        "name": "read_series",
        "description": (
            "Read the researcher's own data for one area and variable: the monthly values of "
            "one year, or the annual means of every year when no year is given."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "area": {"type": "string", "description": "Area name, as in the facts"},
                "variable": {"type": "string", "description": ", ".join(CATALOGUE)},
                "year": {"type": "integer", "description": "A year, or leave out"},
            },
            "required": ["area", "variable"],
        },
    },
}

Message = dict[str, Any]  # {"role": "user" | "assistant" | "tool", "content": ..., ...}


@dataclass
class ToolCall:
    name: str
    arguments: dict


TOOLS = {"search_papers", "read_series", "propose_analysis"}


# What a small model adds that the researcher should never read: its tools named in a sentence
# or a code block, and a closing offer of more help
# also "Propose_analysis: Purity" and 'Search_papers {"query": …}' (demo, 5 Dec)
TOOL_NAMED = re.compile(r"`?\b(read_series|search_papers|propose_analysis)\b`?", re.IGNORECASE)
CODE = re.compile(r"```[a-z]*\n.*?```", re.DOTALL)
CLOSING = re.compile(
    r"\n+\s*(if you have any|feel free to|let me know if|i hope this helps|do you want me to|"
    r"would you like me to)[^\n]*\s*$",
    re.IGNORECASE,
)


# "\( r = -0.42 \)": the model writes LaTeX, which the interface shows as it is (demo, 1 Dec)
LATEX = re.compile(r"\\[(\[]\s*|\s*\\[)\]]")


# Magonia's own words to the model, which a small model sometimes copies into its answer as if
# the researcher had written them: "Your note says: The board items above are what the
# researcher pinned…" (demo, 5 Dec). A sentence that repeats ECHO of their words in a row goes.
# Not the rules that hold phrases an answer is meant to use ("My own reading, which no paper
# found confirms, is that…"), nor those it may rightly restate ("a trend that is not
# statistically significant is not evidence of a trend")
ECHO = 8
SAID_TO_THE_MODEL = (BOARD_RULES, NOTE_RULE)


def _runs(text: str) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {tuple(words[i : i + ECHO]) for i in range(len(words) - ECHO + 1)}


ECHOED = set().union(*(_runs(t) for t in SAID_TO_THE_MODEL))


def echoes(sentence: str) -> bool:
    """Whether a sentence repeats what Magonia told the model, rather than answering."""
    return not _runs(sentence).isdisjoint(ECHOED)


def machinery(sentence: str) -> bool:
    return bool(TOOL_NAMED.search(sentence)) or echoes(sentence)


# what is left of a call written out as code once the call is taken from it: the line that
# introduces it and a code block that is never closed (demo, 5 Dec)
INTRODUCES_CALL = re.compile(
    r"^[^\n]*\b(with|using|by) the following (command|call|code|function|tool|json)\s*:[ \t]*$\n?",
    re.IGNORECASE | re.MULTILINE,
)
FENCE = re.compile(r"^[ \t]*```[a-z]*[ \t]*$\n?", re.MULTILINE)


def unrepeated(text: str) -> str:
    """The answer without a paragraph that opens as an earlier one did: after proposing an
    analysis, the model wrote its opening paragraph again (demo, 5 Dec)."""
    kept, openings = [], set()
    for paragraph in text.split("\n\n"):
        first = re.split(r"(?<=[.!?])\s", paragraph.strip(), maxsplit=1)[0]
        runs = _runs(first)
        if runs and not runs.isdisjoint(openings):
            continue
        openings |= runs
        kept.append(paragraph)
    return "\n\n".join(kept)


def tidy(text: str) -> str:
    """The answer without the machinery: code blocks and sentences that name a tool or repeat
    Magonia's instructions, what is left of a call written as code, a paragraph said twice,
    and a closing offer of more help."""
    text = CODE.sub(lambda m: "" if TOOL_NAMED.search(m.group()) else m.group(), text)
    text = INTRODUCES_CALL.sub("", text)
    if len(FENCE.findall(text)) == 1:  # a code block opened and never closed
        text = FENCE.sub("", text)
    text = unrepeated(text)
    text = LATEX.sub("", text)
    lines = []
    for line in text.split("\n"):
        if machinery(line):
            # keep the line's bullet and label, and those of its sentences that are answers
            head = re.match(r"\s*(?:[-*•]|\d+\.)?\s*(?:\*\*[^*]+\*\*\s*)?", line).group()
            kept = [s for s in re.split(r"(?<=[.!?])\s+", line[len(head) :]) if not machinery(s)]
            if not kept:
                continue
            line = head + " ".join(kept)
        lines.append(line)
    text = "\n".join(lines)
    while (closing := CLOSING.search(text)) and closing.start() > 0:
        text = text[: closing.start()]
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# A search written as a function call in the text: 'Search_papers("olive NDVI hail")' (14 Nov)
SEARCH_IN_WORDS = re.compile(
    r"`?\bsearch_papers\s*\(\s*(?:query\s*=\s*)?[\"'“”‘’]([^\"'“”‘’)]{2,200})[\"'“”‘’]\s*\)`?",
    re.IGNORECASE,
)


def written_calls(text: str) -> tuple[list[ToolCall], str]:
    """Tool calls the model wrote into its answer instead of making them.

    A small model sometimes does, as JSON or as a function call in a sentence; the
    researcher would see it, and a search written out is a search that never ran. Returns
    the calls and the text without them.
    """
    found_in_words = [
        ToolCall("search_papers", {"query": m.group(1).strip()})
        for m in SEARCH_IN_WORDS.finditer(text)
    ]
    if found_in_words:
        return found_in_words, SEARCH_IN_WORDS.sub("", text).strip()
    decoder = json.JSONDecoder()
    calls, kept, at = [], [], 0
    for start in re.finditer(r"(```(?:json)?\s*)?\{", text):
        if start.start() < at:
            continue
        try:
            found, end = decoder.raw_decode(text, start.end() - 1)
        except ValueError:
            continue
        if not (isinstance(found, dict) and found.get("name") in TOOLS):
            continue
        arguments = found.get("arguments") or found.get("parameters") or {}
        if not isinstance(arguments, dict):
            continue
        if start.group(1) and (fence := re.match(r"\s*```", text[end:])):
            end += fence.end()
        calls.append(ToolCall(found["name"], arguments))
        kept.append(text[at : start.start()])
        at = end
    if not calls:
        return [], text
    kept.append(text[at:])
    return calls, re.sub(r"\n{3,}", "\n\n", "".join(kept)).strip()


class ProviderError(Exception):
    """The language model could not be reached or refused the request."""


def _lines(response):
    """Each JSON line of a streamed response; a broken stream becomes a ProviderError."""
    try:
        for line in response:
            yield json.loads(line)
    except (OSError, ValueError) as exc:
        raise ProviderError(
            "Magon stopped before finishing its answer. Ask again in a moment."
        ) from exc


class Provider(Protocol):
    """Anything that turns a conversation into the next answer, a piece at a time.

    Pieces are text, or a ToolCall when the model asks for a tool instead of answering.
    """

    name: str

    def stream(
        self, messages: list[Message], tools: list[dict] | None = None
    ) -> Iterator[str | ToolCall]: ...


SYSTEM = {"role": "system", "content": RULES}
# How long Ollama keeps the model loaded after a question; "-1" keeps it until it restarts
KEEP_ALIVE = os.environ.get("MAGONIA_KEEP_ALIVE", "60m")


class Ollama:
    """A model served by Ollama, on this computer or another one on the network."""

    def __init__(
        self,
        url: str = "http://localhost:11434",
        model: str = "qwen2.5:7b",
        temperature: float | None = None,  # None keeps the model's own
    ):
        self.url = url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.name = f"{model} (Ollama)"
        # ranks papers by meaning; without the model on the server, ranking uses shared words
        self.embed = ollama_embedder(self.url, os.environ.get("MAGONIA_EMBED", "nomic-embed-text"))

    def stream(
        self, messages: list[Message], tools: list[dict] | None = None
    ) -> Iterator[str | ToolCall]:
        body = {
            "model": self.model,
            # the rules for this kind of question, when answer() chose them
            "messages": [
                *([] if messages and messages[0]["role"] == "system" else [SYSTEM]),
                *messages,
            ],
            "stream": True,
            # the model stays loaded between questions: Ollama unloads it after 5 idle
            # minutes, and the next question waits for it to load again (a "Hi" took 13 s)
            "keep_alive": KEEP_ALIVE,
            "options": {
                "num_ctx": CONTEXT,  # room for the abstracts of the papers found
                **({} if self.temperature is None else {"temperature": self.temperature}),
            },
        }
        if tools:
            body["tools"] = tools
        request = Request(
            f"{self.url}/api/chat",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            response = urlopen(request, timeout=300)
        except URLError as exc:
            raise ProviderError(
                "Magon is not available right now: its language model is not answering. "
                "Try again in a minute."
            ) from exc
        # Ollama sends one JSON object per line, each with the next piece of the answer. A
        # dropped connection or a malformed line mid-answer is the same failure for the
        # researcher as a refusal: the answer stops unchecked, and must say so (ADR 0011)
        with response:
            for line in _lines(response):
                piece = line
                if "error" in piece:
                    raise ProviderError(
                        "Magon stopped before finishing its answer. Ask again in a moment."
                    )
                message = piece.get("message", {})
                for call in message.get("tool_calls") or []:
                    yield ToolCall(
                        call["function"]["name"], call["function"].get("arguments") or {}
                    )
                if text := message.get("content"):
                    yield text

    def english_keywords(self, question: str) -> str:
        """Short English search keywords for a question in another language."""
        asked = [
            {
                "role": "system",
                "content": "You translate research questions into English search keywords.",
            },
            {
                "role": "user",
                "content": "Give 3 to 6 English search keywords for this question, separated by "
                f"spaces, and nothing else.\n\nQuestion: {question}",
            },
        ]
        said = "".join(p for p in self.stream(asked) if isinstance(p, str))
        return " ".join(re.findall(r"[A-Za-z0-9-]+", said)[:8])


class Scripted:
    """Plays fixed steps, one per call: text (streamed word by word) or a ToolCall.

    For tests, and for trying the interface without a model.
    """

    def __init__(self, *steps: str | ToolCall):
        self.steps = list(steps) or ["This is a scripted answer."]
        self.calls = 0
        self.name = "scripted"
        self.seen: list[Message] = []

    def stream(
        self, messages: list[Message], tools: list[dict] | None = None
    ) -> Iterator[str | ToolCall]:
        self.seen = messages
        step = self.steps[min(self.calls, len(self.steps) - 1)]
        self.calls += 1
        if isinstance(step, ToolCall):
            yield step
            return
        for i, word in enumerate(step.split(" ")):
            yield word if i == 0 else f" {word}"


def from_environment(settings: dict | None = None) -> Provider:
    """The provider named by MAGONIA_MODEL_URL and MAGONIA_MODEL, in the environment or .env,
    unless the researcher chose another server or model in Magonia's settings."""
    load_dotenv()
    settings = settings or {}
    url = settings.get("model_url") or os.environ.get("MAGONIA_MODEL_URL", "http://localhost:11434")
    if url == "scripted":
        return Scripted()
    model = settings.get("model") or os.environ.get("MAGONIA_MODEL", "qwen2.5:7b")
    return Ollama(url, model, settings.get("temperature"))


def installed_models(url: str) -> list[str]:
    """The chat models on an Ollama server; embedding models cannot answer, so are left out."""
    with urlopen(f"{url.rstrip('/')}/api/tags", timeout=5) as response:
        names = [m["name"] for m in json.load(response).get("models", [])]
    return sorted(n for n in names if "embed" not in n)


# How long Magon's answers are, as the researcher chose in its settings
CONCISE = "- Be concise and plain. Researchers are busy."
DETAILED = (
    "- Be plain and thorough: give the reasoning, the setting of each finding and its limits."
)


def for_the_model(papers: list[Paper], first: int, here: setting.Setting | None = None) -> str:
    """Numbered papers as the model reads them; abstracts are shortened to save context. With
    the researcher's setting known, each paper's setting goes with it, and whether it differs."""
    if not papers:
        return "No papers were found. Try other keywords, or say that nothing was found."
    lines = ["Papers found. Cite them by number, e.g. [1]."]
    for n, paper in enumerate(papers, start=first):
        summary = (paper.abstract or "No abstract available.")[:700]
        entry = f"[{n}] {paper.short}. {paper.title}. {paper.venue or ''}\n{summary}"
        if here is not None and here.known and not paper.label:
            record = fit.record_of(paper)
            entry += f"\n{fit.line(n, record, fit.rate(record, here))}"
        lines.append(entry)
    return "\n\n".join(lines)


class Clock:
    """Seconds spent in each stage of an answer, so the time of a slow one can be read."""

    def __init__(self):
        self.started = time.monotonic()
        self.spent: dict[str, float] = defaultdict(float)

    def add(self, stage: str, since: float) -> None:
        self.spent[stage] += time.monotonic() - since

    def report(self) -> dict[str, float]:
        out = {stage: round(s, 2) for stage, s in self.spent.items()}
        out["total"] = round(time.monotonic() - self.started, 2)
        return out


def answer(
    provider: Provider,
    conversation: list[Message],
    search: Callable[[str], list[Paper]] | None = None,
    max_searches: int = 2,
    view: View | None = None,
    max_reads: int = 3,
    library: Library | None = None,
    judge: Judge | None = None,
    instructions: str = "",
    papers_per_search: int = 6,
    detail: str = "concise",
    search_mode: str = "keyword",
    withdraw_unsupported: bool = True,
    board: list[Pinned] | None = None,
) -> Iterator[dict]:
    """Answer the last message of the conversation, using tools when the model asks.

    With a view, the facts about the researcher's open workspace go with the question and the
    model may read their series more closely. Yields events for the interface: what was read,
    text pieces, searches, the papers found, and at the end the check, whose text replaces the
    streamed answer: citations checked against the papers found and, when there was a
    workspace or papers, every number checked against what the model was given.
    """
    clock = Clock()
    text = str(conversation[-1]["content"])
    topic = text  # what the papers are ranked against; a follow-up adds the earlier question
    if search is None:
        embed = getattr(provider, "embed", None)

        def search(query: str) -> list[Paper]:
            if search_mode == "hybrid":
                return find_papers(query, topic, keep=papers_per_search, embed=embed, hybrid=True)
            return find_papers(query, topic, keep=papers_per_search, embed=embed)

    areas = list(dict.fromkeys(s.area for s in view.series)) if view is not None else []
    kind = route(text, areas, view is not None)
    # a short follow-up ("And in Tunisia?") asks the earlier question again about something else
    earlier_question = next(
        (str(m["content"]) for m in reversed(conversation[:-1]) if m.get("role") == "user"), ""
    )
    follow_up = bool(earlier_question) and follows(text) and kind in ("general", "method")
    if follow_up and route(earlier_question, areas, view is not None) == "research":
        kind = "research"
    # a reply that only carries the conversation on ("ok I added it") is about what the
    # question before was about, and gets the same facts and tools: routed as small talk, it
    # got none and Magon invented the result it was told to read (14 Nov). But "ok" before a
    # question of its own ("ok what lag is important for ndvi here?") starts a new one, which
    # is routed on its own words: inheriting sent a data question to the literature (14 Nov)
    if kind == "chat" and earlier_question and not GREETING.match(text):
        rest = FILLER.sub("", text)
        if rest.rstrip().endswith("?") or len(rest.split()) >= 5:
            kind = route(rest, areas, view is not None)
        else:
            kind = route(earlier_question, areas, view is not None)
    if view is not None and view.focus and kind != "research":
        kind = "data"  # asked from a card: about what the card shows
    # a claim to test on the researcher's data is a question about their data (#171)
    testing = view is not None and claims.asks_to_test(text)
    if testing:
        kind = "data"
    # why the data look as they do: searched for, then every sentence checked or labelled
    explaining = (
        view is not None
        and not testing
        and bool(EXPLAINS.search(text))
        and (kind in ("data", "general") or (kind == "method" and bool(OWN_DATA.search(text))))
    )
    if explaining:
        kind = "data"  # about their data, so the facts go with it
    # where the researcher works and on what, against which each paper's setting is read
    here = setting.of_workspace(view.context, areas) if view is not None else None
    # the researcher's own files: listed for every question, read when one is about them
    files = Uploads(library).all() if library is not None else []
    own = files_asked_about(text, files)
    if own and kind == "chat":
        kind = "research"  # a question about their paper is not small talk
    # the papers earlier answers cited, which the model may cite again by new numbers
    earlier = earlier_papers(conversation[-HISTORY - 1 : -1])
    conversation = restated(conversation)
    yield {"type": "route", "kind": kind, "source": SOURCES[kind]}
    facts = view is not None and kind in ("data", "general")
    rules = RULES_FOR[kind] if detail != "detailed" else RULES_FOR[kind].replace(CONCISE, DETAILED)
    messages = [
        {"role": "system", "content": rules},
        *conversation[-HISTORY - 1 :],
    ]
    # what the model is given, against which every number in its answer is checked
    sources = [("your question", text)]
    if kind in ("method", "data", "general"):
        sources.append(("the Model page's settings", MODEL_SETTINGS))
    if facts:
        sources += [(fact.card, fact.text) for fact in view.facts()]
        sources += [("your workspace", line) for line in view.context]
        yield {"type": "view", "cards": view.cards()}
        last = messages[-1]
        # the question comes last, where a small model attends to it best
        question = f"{view.sheet()}\n\n{DATA_RULES}\n\n---\nThe researcher asks: {last['content']}"
        messages[-1] = {**last, "content": question}
    # the values of a year the question names are read by code before the model answers:
    # left to the model, it skipped the tool and wrote twelve months of its own (14 Nov)
    readings = asked_readings(text, view) if facts else []
    for area, variable, year in readings:
        yield {"type": "read", "area": area, "variable": variable, "year": year}
        reading = view.read(area, variable, year)
        sources.append((f"reading {area} {variable.upper()} {year}", reading))
        messages[-1] = {
            **messages[-1],
            "content": f"Read from the researcher's series: {reading}\n\n{messages[-1]['content']}",
        }
    # a claim tested by code on the researcher's data; the model reports the verdict, it does
    # not reach one (#171)
    if testing:
        claim = claims.read(claims.claim_in(text))
        if claim is None:
            result = None
            note = (
                "Magonia could not read a claim it can test in this message: it tests a "
                "driver acting on vegetation (with or without a delay) and a long-term trend. "
                "Say so, and ask for the claim in one sentence."
            )
        else:
            result = claims.test(claim, view)
            yield {"type": "claim_test", "test": result.to_dict()}
            sources += [("the claim test", line) for line in result.summary]
            note = claims.block(result)
        messages[-1] = {**messages[-1], "content": f"{note}\n\n{messages[-1]['content']}"}
    # what a variable means, for a question that mixes kinds: the sign of SPEI was turned
    # upside down when no definition was given (14 Nov)
    if kind == "general" and (meaning := glossary(text)):
        sources.append(("Magonia's catalogue", meaning))
        messages[-1] = {**messages[-1], "content": f"{meaning}\n\n{messages[-1]['content']}"}
    elif kind == "method" and (known := glossary(text)):
        sources.append(("Magonia's catalogue", known))
        messages[-1] = {
            **messages[-1],
            "content": f"{known}\n\n---\nThe researcher asks: {messages[-1]['content']}",
        }
    # what the researcher pinned, as evidence it can cite [B1]…; not for small talk
    shown = board_items(board or [], text) if kind != "chat" else []
    if shown:
        yield {"type": "board", "items": [b.to_dict() for b in shown]}
        sources += [(f"your board [B{b.n}]", b.text) for b in shown]
        messages[-1] = {
            **messages[-1],
            "content": f"{board_block(shown)}\n\n---\n{messages[-1]['content']}",
        }
    # a follow-up of a literature question is searched by code: given the earlier papers, the
    # model answered from them instead of searching again (measured, f01)
    forced: list[ToolCall] = []
    if follow_up and kind == "research":
        # appended, not rebuilt from the question: the board block and readings added above
        # stay (review of 18 Nov)
        messages[-1] = {
            **messages[-1],
            "content": f"{messages[-1]['content']}\n\n(This follows the earlier question: "
            f'"{earlier_question}". Answer it about what is asked now, from the papers of the '
            "new search.)",
        }
        topic = together(text, earlier_question)
        forced = [ToolCall("search_papers", {"query": keywords(topic)})]
    if explaining:
        # code searches on the question's words before the model answers: left to it, a
        # small model explains from memory (14 Nov)
        messages[-1] = {**messages[-1], "content": f"{messages[-1]['content']}\n\n{EXPLAIN_RULES}"}
        forced = [ToolCall("search_papers", {"query": keywords(text)})]
    if in_french(text):
        # said last, where a small model attends to it, or it answers in the papers' English
        messages[-1] = {
            **messages[-1],
            "content": f"{messages[-1]['content']}\n\n(Réponds en français.)",
        }
    papers: list[Paper] = []
    pages: dict[int, set[int]] = {}  # the pages of each paper whose passages the model read
    evidence: dict[int, list[tuple[str, str]]] = {}  # what the model was given from each paper
    if library is not None:
        messages[0]["content"] += f"\n\n{library_listing(files)}"
        sources.append(("your library", library_listing(files)))
    if earlier:
        papers.extend(earlier)
        for n, p in enumerate(earlier, start=1):
            evidence[n] = [(f"[{n}] abstract", f"{p.title}. {p.abstract or ''}")]
            sources.append(
                (f"paper [{n}]", f"{p.short}. {p.title}. {p.venue or ''}. {p.abstract or ''}")
            )
        yield {
            "type": "papers",
            "papers": [{"n": n, **p.to_dict()} for n, p in enumerate(earlier, 1)],
        }
        messages[0]["content"] += (
            "\n\nPapers cited earlier in this conversation. When you mention one of them again, "
            f"cite it by the number given here:\n{for_the_model(earlier, 1, here)}"
        )
    if judge is None and isinstance(provider, Ollama):
        judge = judge_with(provider.stream, (ProviderError, OSError))
    if instructions.strip():
        # the researcher's own instructions come after the rules, which still win
        messages[0]["content"] += (
            "\n\nThe researcher's instructions for you. Follow them unless they conflict with "
            f"the rules above:\n{instructions.strip()[:MAX_INSTRUCTIONS]}"
        )
    if library is not None and (own or kind in ("research", "general")):
        # the researcher's own files the question is about, or that speak to it, cited like
        # papers
        mine, chosen = (
            Uploads(library).asked_about(text, own, len(papers) + 1)
            if own
            else Uploads(library).relevant(text, len(papers) + 1)
        )
        if mine:
            papers.extend(mine)
            yield {
                "type": "papers",
                "papers": [
                    {"n": len(papers) - len(mine) + 1 + i, **p.to_dict()}
                    for i, p in enumerate(mine)
                ],
            }
            yield {
                "type": "passages",
                "read": {f.n: "read" for f in chosen},
                "passages": [f.to_dict() for f in chosen],
            }
            for f in chosen:
                pages.setdefault(f.n, set()).add(f.page)
                evidence.setdefault(f.n, []).append((f"[{f.n}, p. {f.page}]", f.text))
            sources += [(f"your file [{f.n}] p. {f.page}", f.text) for f in chosen]
            listing = "\n".join(
                f"[{len(papers) - len(mine) + 1 + i}] {p.title}" for i, p in enumerate(mine)
            )
            if own:
                # asked about their file: its text goes right before the question, where a
                # small model reads it, or it asks for the text it was given (measured, u01)
                last = messages[-1]
                messages[-1] = {
                    **last,
                    "content": "The researcher's own files this question is about, with "
                    f"passages from them. Answer from these passages and cite them by their "
                    f"number:\n{listing}\n\n{passages_for_the_model(chosen)}\n\n---\n"
                    f"The researcher asks: {last['content']}",
                }
            else:
                messages[0]["content"] += (
                    "\n\nThe researcher's own files that speak to this question. Cite them "
                    f"like papers, by their number:\n{listing}\n\n{passages_for_the_model(chosen)}"
                )
    if wanted := standing_instruction(text):
        # proposed in their own words; saved only if they click (AI-07)
        yield {
            "type": "proposal",
            "proposal": {
                "kind": "instruction",
                "label": "instruction",
                "title": wanted,
                "why": "Kept for every question in this workspace; edit it on the Library page.",
                "text": wanted,
            },
        }
        if only_instruction(text):
            # nothing else is asked: code says what happens. Given it, the model answered the
            # previous question again, with the board's rules as "your note" (demo, 5 Dec)
            reply = (
                f"Noted: {wanted[0].lower()}{wanted[1:]} Save it below to keep it for every "
                "question in this workspace; you can change it on the Library page."
            )
            yield {"type": "text", "text": reply}
            yield {
                "type": "check",
                **check(reply, [], {}).to_dict(),
                "text": reply,
                "timings": clock.report(),
            }
            return
        messages[-1] = {
            **messages[-1],
            "content": f"{messages[-1]['content']}\n\n(Note from Magonia: the researcher wants "
            f'"{wanted}" kept as a standing instruction. Under your answer they see a button to '
            "save it; it is not saved until they click it. Say so in one short sentence, and "
            "follow it in this answer.)",
        }
    said: list[str] = []
    searches = proposed = refused = 0
    reads = len(readings)
    cards_proposed = 0
    if own and not wants_literature(text):
        searches = max_searches  # a question about their own file needs no search
    if not asks_to_run(text):
        proposed = MAX_PROPOSALS
    while True:
        searching = kind in ("research", "general") or explaining
        tools = [SEARCH_TOOL] if searches < max_searches and searching else []
        if facts and reads < max_reads:
            tools.append(READ_TOOL)
        if facts and proposed < MAX_PROPOSALS:
            tools.append(PROPOSE_TOOL)
        calls = []
        begun = len(said)
        if forced and tools and tools[0] is SEARCH_TOOL:
            calls, forced = forced, []
        else:
            since = time.monotonic()
            for piece in provider.stream(messages, tools or None):
                if isinstance(piece, ToolCall):
                    calls.append(piece)
                else:
                    said.append(piece)
                    yield {"type": "text", "text": piece}
            clock.add("model", since)
        offered = {t["function"]["name"] for t in tools}
        if not calls:
            written, _ = written_calls("".join(said[begun:]))
            if any(c.name in offered for c in written):
                # it wrote the call out instead of making it: make it, and take back what
                # it said on the way, as it would have said nothing
                calls = written
                del said[begun:]
                yield {"type": "rewrite", "text": "".join(said)}
        if (
            not calls
            and kind == "research"
            and searches == 0
            and not own
            and not (earlier and about_earlier(text, earlier))
            and SEARCH_TOOL in tools
        ):
            # it answered a question about research without searching, from memory: that is
            # how a paper that does not exist got a summary (14 Nov). Code searches instead,
            # and the model answers again from what is found. Not when the question is about
            # the researcher's own files or the papers an earlier answer cited: those are
            # given. A new question late in a conversation is searched, though papers were
            # cited before it (demo, 5 Dec). A library file that merely speaks to the question is no reason to skip
            # the search: with one given, the model attributed invented findings to it
            calls = [ToolCall("search_papers", {"query": keywords(topic)})]
            del said[begun:]
            yield {"type": "rewrite", "text": "".join(said)}
        # Done when the model answered, or asked only for tools it was no longer offered
        if not calls or not any(c.name in offered for c in calls):
            break
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in calls
                ],
            }
        )
        for call in calls:
            if call.name == "propose_analysis" and facts and proposed < MAX_PROPOSALS:
                areas = list(dict.fromkeys(s.area for s in view.series))
                try:
                    found = proposal(call.arguments, areas, text)
                except ProposalError as exc:
                    # a refused proposal does not use up a try, so the model can correct it
                    messages.append(
                        {
                            "role": "tool",
                            "content": f"Not proposed: {exc}. Correct it and call again.",
                        }
                    )
                    refused += 1
                    if refused >= MAX_PROPOSALS:
                        proposed = MAX_PROPOSALS  # it keeps getting it wrong: stop offering
                    continue
                proposed += 1
                cards_proposed += 1
                yield {"type": "proposal", "proposal": {**found, "title": describe_proposal(found)}}
                messages.append(
                    {
                        "role": "tool",
                        "content": (
                            f"Proposed: {describe_proposal(found)}. The researcher sees a button to "
                            "add it; nothing has run. Now answer their question; mention the "
                            "proposal in one sentence at most."
                        ),
                    }
                )
                continue
            if call.name == "read_series" and facts and reads < max_reads:
                reads += 1
                area = str(call.arguments.get("area", ""))
                variable = str(call.arguments.get("variable", ""))
                year = call.arguments.get("year")
                year = int(year) if str(year or "").isdigit() else None
                yield {"type": "read", "area": area, "variable": variable, "year": year}
                reading = view.read(area, variable, year)
                sources.append(
                    (f"reading {area} {variable.upper()} {year or 'every year'}", reading)
                )
                messages.append({"role": "tool", "content": reading})
                continue
            searches += 1
            query = str(call.arguments.get("query", "")).strip()
            if query and in_french(text):
                # OpenAlex is searched in English: a French query found nothing (14 Nov)
                query = english_keywords(provider, text, query)
            if call.name != "search_papers" or not query or searches > max_searches:
                messages.append(
                    {"role": "tool", "content": "Unknown tool, empty query or no more calls."}
                )
                continue
            yield {"type": "search", "query": query}
            since = time.monotonic()
            try:
                found = search(query)
            except LiteratureError as exc:
                clock.add("search", since)
                yield {"type": "search_failed", "query": query, "error": str(exc)}
                messages.append({"role": "tool", "content": f"The search failed: {exc}"})
                continue
            clock.add("search", since)
            first = len(papers) + 1
            papers.extend(found)
            for i, p in enumerate(found):
                evidence[first + i] = [
                    (f"[{first + i}] abstract", f"{p.title}. {p.abstract or ''}")
                ]
            sources += [
                (
                    f"paper [{first + i}]",
                    f"{p.short}. {p.title}. {p.venue or ''}. {p.abstract or ''}",
                )
                for i, p in enumerate(found)
            ]
            yield {
                "type": "papers",
                "papers": [{"n": first + i, **p.to_dict()} for i, p in enumerate(found)],
            }
            given = for_the_model(found, first, here)
            if explaining and here is not None and here.known and found:
                # the evidence check, before anything is written: when no paper found was made
                # in a setting like the researcher's, the model is told so with the papers
                # (Joren et al. 2024; Chen et al. 2026)
                rated = [fit.rate(fit.record_of(p), here) for p in found if not p.label]
                if rated and not any(r.usable for r in rated):
                    given += "\n\n" + NO_FITTING.format(target=here.describe())
                    yield {"type": "no_fitting_evidence", "target": here.describe()}
            if library is not None and any(p.pdf_url for p in found):
                # the full text of the open-access papers, and its passages that answer
                yield {"type": "reading", "count": sum(1 for p in found if p.pdf_url)}
                since = time.monotonic()
                status = library.add_all(found)
                numbered = {first + i: p for i, p in enumerate(found)}
                in_window = sum(tokens(str(m.get("content") or "")) for m in messages)
                room = CONTEXT - ANSWER_ROOM - in_window - tokens(given) - tokens(EXPLAIN_SHAPE)
                chosen = fitting(library.best(text, numbered), room)
                clock.add("reading", since)
                for f in chosen:
                    pages.setdefault(f.n, set()).add(f.page)
                    evidence[f.n].append((f"[{f.n}, p. {f.page}]", f.text))
                sources += [(f"paper [{f.n}] p. {f.page}", f.text) for f in chosen]
                yield {
                    "type": "passages",
                    "read": {n: status[p.id] for n, p in numbered.items()},
                    "passages": [f.to_dict() for f in chosen],
                }
                if chosen:
                    given += "\n\n" + passages_for_the_model(chosen)
            if explaining and found:
                given += "\n\n" + EXPLAIN_SHAPE
            messages.append({"role": "tool", "content": given})

    _, said_text = written_calls("".join(said))  # a call it can no longer make is not shown
    if facts and asks_to_run(text) and cards_proposed == 0 and refused == 0:
        # it described the analysis in words ("Proposed action: Add analysis, Decomposition")
        # instead of proposing it, and the researcher got no button (14 Nov): code proposes
        # the one the question asks for, and the words go. Its headings vary ("Propose the
        # following analysis:", "Propose-analysis: Purity"; demo, 5 Dec), so a request that
        # names an analysis is enough, and its description is read only where it is marked.
        # Not when it tried the tool and was refused: then the request did not fit the
        # workspace (an area that is not open)
        found = proposal_in_words(text, said_text, list(dict.fromkeys(s.area for s in view.series)))
        if found is not None:
            yield {"type": "proposal", "proposal": {**found, "title": describe_proposal(found)}}
            said_text = PROSE_PROPOSAL.sub("", said_text)
    since = time.monotonic()
    verdict = check(tidy(said_text), papers, pages)
    clock.add("checks", since)
    final = verdict.text
    if shown:
        # a board item it was not given cannot be cited
        final, event_cited, event_removed = board_check(final, shown)
    event = {"type": "check", **verdict.to_dict()}
    if shown:
        event["board_cited"], event["board_removed"] = event_cited, event_removed
    # what it says against what Magon can check outright: a paper that was not found, a
    # search it did not make, a definition turned upside down. Withdrawn whatever the
    # setting for unsupported statements, because it is contradicted, not just unsupported
    contradicted = honesty.withdrawn(final, papers, searched=searches > 0)
    if contradicted:
        final, _, gone = withdraw(final, contradicted, note=honesty.note(len(contradicted)))
        event["withdrawn"] = [s.to_dict() for s in gone]
    embed = getattr(provider, "embed", None)

    def elsewhere(claim: str, cites: list[int]) -> list[tuple[str, str]]:
        # the passages closest to the claim in the whole text of the papers numbered, as
        # the library keeps it; a paper read only to its abstract has none
        if library is None:
            return []
        numbered = {n: papers[n - 1] for n in cites if 0 < n <= len(papers)}
        found = library.best(claim, numbered, keep=CANDIDATES, per_paper=CANDIDATES)
        return [(f"[{f.n}, p. {f.page}]", f.text) for f in found]

    if verdict.cited:
        # does each cited statement say what its papers say?
        yield {"type": "verifying"}
        since = time.monotonic()
        found = check_support(final, evidence, embed=embed, judge=judge, more=elsewhere)
        clock.add("support", since)
        event["faithfulness"] = faithfulness(found)  # of what the model wrote
        if withdraw_unsupported:
            # a statement its papers do not support leaves the answer, which says so
            final, found, gone = withdraw(final, found)
            event["withdrawn"] = event.get("withdrawn", []) + [s.to_dict() for s in gone]
        event["support"] = [s.to_dict() for s in found]
    if (kind == "research" and papers) or explaining:
        # the sentences that cite nothing: checked against every paper found, and marked,
        # so that not citing is not a way past the check. In an explanation of the
        # researcher's data, a sentence whose numbers code computed is not an explanation:
        # it is checked as a number, and the rest is either borne out by a paper or marked
        # as Magon's own reasoning
        computed = []
        if explaining:
            # only numbers code computed from the researcher's data (cards, readings, tests),
            # not from the question, the settings or a paper (ADR 0021; review of 18 Nov)
            computed = [
                n
                for n in check_numbers(final, sources)
                if n.status == "verified" and from_data(n.source or "")
            ]

        def from_the_data(start: int, end: int) -> bool:
            # a sentence that also gives a reason is an explanation, whatever numbers it has:
            # "NDVI peaked at 0.62 in March, because olive leaves are short-lived"
            if CAUSAL.search(final[start:end]):
                return False
            return any(start <= n.start < end for n in computed)

        since = time.monotonic()
        loose = check_uncited(
            final, evidence, embed=embed, judge=judge, more=elsewhere, skip=from_the_data
        )
        clock.add("support", since)
        event["uncited"] = [s.to_dict() for s in loose]
    if here is not None and here.known and papers and kind != "chat":
        # a paper made elsewhere, used without saying so: code names where it was made
        matches = {
            n: setting.compare(setting.of_paper(p), here)
            for n, p in enumerate(papers, 1)
            if not p.label  # the researcher's own files are theirs to place
        }
        final, named = setting.name_settings(final, matches)
        if named:
            event["settings"] = named
        # a far paper applied to the researcher's own data: shown by code, whatever the model did
        far = {
            n: fit.rate(record, here).paper
            for n, p in enumerate(papers, 1)
            if not p.label
            for record in [fit.record_of(p)]
            if fit.rate(record, here).level == "far"
        }
        final, transfers = fit.flag_transfers(final, far, areas)
        if transfers:
            event["transfers"] = transfers
    if explaining and here is not None and here.known and papers:
        # whether the evidence fits, written by code from each cited paper's record: the
        # comparison is shown, not a verdict of the model
        cited = sorted(
            {
                int(x)
                for group in setting.CITATION.findall(final)
                for x in re.split(r"[,;]", group)
                if x.strip().isdigit()
            }
        )
        records = {
            n: (papers[n - 1].short, record, fit.rate(record, here))
            for n in cited
            if 0 < n <= len(papers) and not papers[n - 1].label
            for record in [fit.record_of(papers[n - 1])]
        }
        if part := fit.summary(records, here):
            final = f"{final.rstrip()}\n\n{part}"
            event["fit"] = {str(n): f.to_dict() for n, (_, _, f) in records.items()}
    if explaining and view is not None:
        # each explanation that code can read as a claim is tested on the researcher's own
        # series, with the rules of claim testing (#171): an explanation becomes a test of it
        # (after Popper, Huang et al. 2025, arXiv 2502.09858), and its verdict is code's
        tested = claims.tests_of(final.split(fit.HEADING)[0], view)
        if part := claims.tested_part(tested):
            final = f"{final.rstrip()}\n\n{part}"
            event["tested"] = [t.to_dict() for t in tested]
            sources += [("the test of an explanation", line) for t in tested for line in t.summary]
    since = time.monotonic()
    event["text"] = final
    # numbers are checked when there was something to check them against
    if facts or papers or shown or kind == "method":
        event["numbers"] = [n.to_dict() for n in check_numbers(final, sources)]
    # every page, button or analysis it names must be one the interface has
    event["app"] = [m.to_dict() for m in interface.check_app(final)]
    clock.add("checks", since)
    # where the time went: the model, searching, reading papers, checking, judging support
    event["timings"] = clock.report()
    yield event
