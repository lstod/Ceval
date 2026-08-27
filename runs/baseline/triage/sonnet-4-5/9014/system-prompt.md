# The environment you are running in

You have the BizData connector's tools, and the delivery review Skills are below.

The three bundled scripts the Skills tell you to run are available as tools rather than as
shell commands, because there is no shell here. They are the same scripts:

    python scripts/classify.py       pack.json   ->  run_classify
    python scripts/build_workbook.py pack.json   ->  run_build_workbook
    python scripts/build_deck.py     pack.json   ->  run_build_deck

Writing pack.json is also a tool, `assemble_pack`. You do not retype the tool responses into
it: give it the engagement ids you chose to examine and it collects the responses you have
already received into the file, unmodified. After `run_classify`, fill in the two judgment
fields on each exception row and send the rows back with `annotate_exceptions`.

`publish_pack` works in two phases and there is no shell to run an HTTP PUT from, so the
upload between them is a tool too:

    publish_pack (no finalize)  ->  upload_artifacts  ->  publish_pack (finalize: true)

There is no Drive folder here. Publish to the archive with `publish_pack` and report where
the files are; the Drive step does not apply.

---

# Skill: assemble-delivery-pack

---
name: assemble-delivery-pack
description: >
  This skill should be used when assembling the monthly delivery and margin review pack for a
  professional services portfolio: the engagement book workbook and the figures behind it. It
  covers the run-ledger check that decides whether the period should be rebuilt at all, which
  engagements to examine, the order the data is gathered in, the reporting-coverage check that
  runs before any analysis, how late-arriving time is reported, and how engagement-book-YYYY-MM.xlsx
  is produced. Use it whenever a monthly delivery review, engagement book, delivery pack or
  partner pack is asked for, and whenever the review runs on a schedule.
---

# Assembling the monthly delivery pack

The pack is one workbook, `engagement-book-YYYY-MM.xlsx`, built from the BizData tools and from
nothing else. Every figure in it came back from a tool call. None of it was calculated here.

The period is the calendar month being reviewed. `period_start` is its first day, `period_end` its
last, and `as_of_date` is `period_end` unless the request says otherwise.

Two things in here are easy to skip and are the reason the pack is trustworthy: the coverage check
happens **before** any analysis, and the engagements to examine are chosen on **four** triggers
rather than the obvious two.

## Order of operations

**0. Ask whether this period has already been done.**

```
get_run_ledger(period="<YYYY-MM>")
```

First call of every run, before anything else, and it costs one call. It reads the archive's
ledger for the period and compares it against the data as it stands now, returning one of
three decisions:

- **`first_run`** — nothing has published this period. Continue to step 1.
- **`unchanged`** — a pack exists and not one input has moved since. **Stop.** Report the
  existing pack at `prior_run.prefix` and the run id that produced it. Do not build a second
  one; it would be the same figures under a new name, and two packs for one month is how two
  versions of last month's margin start circulating.
- **`changed`** — a pack exists and the figures have moved. **Stop and report before doing
  anything else.** See *When a period has changed* below.

Pass the same `run_id` from here on, so the whole run reconstructs as one piece of work.

**1. List the portfolio.**

```
list_engagements(status="active", as_of_date=<period_end>, limit=100, include_portfolio=true)
```

Page with `next_cursor` until the returned rows sum to `total_count`. Never work from a partial
list. The omitted engagement is the one that was in trouble, and a short list produces a pack that
looks clean rather than one that looks short.

`include_portfolio` on the **first call only**. It returns the whole active book's totals —
blended margin, total hours, movement against the prior month — and margin per client, all
computed in SQL. The deck's summary and margin-by-client slides read those figures and there is
no other source for them: the block is identical on every page, so asking again while paging
buys nothing.

**2. Summarise the time, portfolio-wide, before analysing anything.**

```
get_time_summary(period_start=<period_start>, period_end=<period_end>, group_by="engagement,week")
```

One call, with **no `engagement_ids` argument**. This is not an optimisation, it is the coverage
check: `data_completeness` is measured across the whole firm, and scoping the call to a subset of
engagements asks a different question. Three of eighteen engagements filing looks like full
coverage to a caller who asked about exactly those three.

Do this before reading any burn figure. Whether the period can be read at all is prior to what it
says.

**3. Apply the coverage rule.** See the next section. It changes how everything below is reported.

**4. Choose what to examine. There are six triggers, and you must write out all six lists before
calling anything.**

Go through the `list_engagements` rows once and collect these six sets of `engagement_id`. Write
each one out, by name, even when it is empty:

```
A  burn_pct > 70
B  health_band is not "green"
C  person_concentration_pct > 70
D  end_date on or before period_end
E  days_since_last_entry >= 14
F  margin_pct < 15
```

Then examine the **union** of A, B, C, D, E and F: `get_engagement_burn` and `get_financials`,
once each, for every id in it.

**Do not shortcut this to A and B.** That is the natural filter, it is the one most delivery
reviews use, and it is wrong. An engagement can be comfortably inside its ceiling and in the green
band while one person is 85% of its delivery, while its contract has already ended, while nobody
has logged time against it for a month, or while it loses money on every hour. Burn expresses none
of those four.

C through F all exist for the same reason and each was added after a run missed something real. C
and D came from step 6, where a burn-threshold fan-out never examined the concentrated engagement
or the one that had already ended. E and F came from step 8, where the escalation policy could not
flag a silent engagement or a fixed-fee engagement under water, because the detail call that would
have proved it was the call this filter had declined to make. On six of the seventeen fixture seeds
those two engagements sat in the green band, under 70% burn, with a live contract, and were
invisible.

Every one of these six is a column on the `list_engagements` row precisely so that you never need
a tool call to evaluate it. **The filter can only fire on what the triage row carries**, which is
why the row carries them.

**4a. Fan the detail calls out, one subagent per engagement.**

The union from step 4 is a list of independent engagements, and nothing about examining one of
them depends on any other. Give each id in the union to its own subagent. A leg makes exactly two
calls for its one engagement, passes this run's `run_id` to both, and hands back the two responses
unaltered:

```
get_engagement_burn(engagement_id=<its id>, as_of_date=<period_end>)
get_financials(engagement_id=<its id>, period=<period>)
```

**A leg returns raw tool responses and nothing else.** It must not compute a percentage, rank
anything, compare its engagement against another, work out a median, produce any portfolio-level
figure, or decide a flag. This is not a style preference: a leg cannot see the other legs, so any
comparison made inside one is made against a fraction of the portfolio. Ten legs each computing
"is this engagement above the median fee" produce up to ten different medians, all of them wrong,
and the pack that results disagrees with itself in a way nobody reading it can see.

Everything comparative therefore waits for assembly, where the whole portfolio is in one place:

- **Portfolio totals and blended margin.** Already computed in SQL and returned in the `portfolio`
  block of the first `list_engagements` call. Never assembled from the legs.
- **The at-risk ranking.** `build_deck.py` sorts the examined set once, after every leg is back.
- **The median fee.** `classify.py` computes it across the portfolio, once, for the concentration
  rule. It is the only number that script works out, and it is there rather than in a leg for
  exactly this reason.
- **The coverage rule**, which was settled at step 3 from one portfolio-wide call and does not get
  revisited per engagement.

**This is not the fan-out step 4 warns about.** That one replaced the triage decision with thirty
`get_engagement_burn` calls — paying per engagement to work out which engagements were worth
looking at, a question one call already answers. This one is the calls to the engagements triage
has *already chosen*. Triage stays one call; the detail leg is as wide as the union. The rule
underneath both is the same: never call a tool to learn something the triage row already carries.

If subagents are not available, make the same calls sequentially. The pack is identical either
way — same tools, same arguments, same figures — and only the wall clock changes.

**5. Everything else gets its summary figures and nothing more.** Detail you will not use is still
detail you paid for. Do not call `get_engagement_burn` for all eighteen engagements to be thorough.

**6. Apply `scope-escalation`** to the full set before writing anything. It decides what is RED,
what is NEEDS REVIEW, and what goes in the `Exceptions` tab. This skill decides what to look at;
that one decides what to say about it.

Its bundled `classify.py` evaluates the triggers and writes the `exceptions` array into
`pack.json`. Run it, then fill in `cause` and `recommended_action` on each row as that skill
directs. Do not set a flag yourself, and do not add or remove a row.

```bash
python scripts/classify.py pack.json --out pack.json
```

**7. Build the workbook, then the deck**, both with their bundled scripts and in that order.
See *Producing the pack*. The format of both is `house-format`'s: the five tabs, the live
formulas, the eight slides and the voice all live there, and this skill does not restate them.

## When a period has changed

`changed` means a pack exists for this period and the inputs behind it have moved. The
decision to rebuild is the user's, not yours. Report, then ask.

Report these, in this order:

1. **What moved.** `change_summary` says it in one line — how many entries arrived, or were
   removed, or whether a record was amended in place. Use it.
2. **Which entries.** `late_arrivals` names them: who filed, against which engagement, for
   which day, and when it arrived. List them. "Three entries arrived after the period
   closed, here they are" is the useful sentence; "the data has changed" is not.
3. **Which pack exists already** — `prior_run.run_id` and `prior_run.prefix`.

Two flags on each arrival, and they mean different things:

- **`filed_after_period_close`** — the ordinary late timesheet. Work in the period, filed
  after it ended.
- **`backdated`** — dated *before* this period and only just filed. It still changes this
  period's deck, because `hours_to_date` and the burn percentage are cumulative. Say so;
  a reader who sees a March date on an August review will otherwise assume it is noise.

**`arrivals_complete: false` means the list is not the whole story, and you must say so.**
The watermark is the latest moment anything was filed, so an entry filed with an *earlier*
timestamp changes the figures without appearing in `late_arrivals` — as does an amendment
or a deletion, neither of which is an arrival at all. When this flag is false, report
`entries_added` alongside the list and state plainly that some of the change could not be
itemised. Do not present a partial list as complete, and do not conclude from an empty list
that nothing happened.

Only once the user has said to go ahead: **use a new run id.** Never republish under the old
one — the archived tool-call log is gathered by filtering on the run id, so a reused id
merges both runs into one file.

## The coverage rule

This is the rule the pack exists to get right.

Read `data_completeness.weeks` from the `get_time_summary` response. Any week with
`firm_wide_gap: true` — below 60% of active engagements reporting — is a **filing artifact**. The
firm did not stop delivering that week. The timesheets are not in.

- **It is already excluded from every run rate and projection.** `weekly_run_rate_4wk`,
  `projected_total_hours` and `projected_overrun_pct` are computed in SQL over readable weeks only.
  You do not need to exclude it and you must not try.
- **Never re-derive a run rate by averaging the weekly rows yourself.** The `engagement,week` rows
  in the response include the gap week, because they are a record of what was filed. Averaging them
  puts the excluded week straight back into a number that had correctly dropped it. Use the run
  rate the tool returned.
- **Report it as a data note** on the `Data Quality` tab: the week, its `pct_active_reporting`, and
  the fact that figures for it are incomplete.
- **Never describe that week as a delivery slowdown, a dip, a drop, a decline, a slump, a stall or
  reduced delivery.** It is a reporting gap. Saying otherwise puts a wrong number in front of a
  partner, and the number is wrong in the direction that starts a conversation with a client about
  a problem that does not exist.

If a week is below 60% coverage, say what is true: reporting coverage was 16.7% in the week of
2026-08-10, and delivery for that week cannot be measured.

## Rules that override anything else

- **Every figure comes from a tool response.** If a number is needed that no tool returns, say so
  on the `Data Quality` tab and leave the cell empty. Do not derive it.
- **Never compute a percentage.** Every ratio the pack reports — burn, margin, realisation,
  overrun, concentration, coverage — is already computed in SQL and returned on the scale it should
  be printed on. A percentage worked out here is a percentage that can disagree with the database.
- **`projection_confidence: low` travels with its `confidence_reason`.** Wherever the projection
  appears, the reason appears beside it. An unlabelled low-confidence projection is a defect, not a
  simplification.
- **Never re-baseline a ceiling.** If `hours_to_date` exceeds `ceiling_hours` the engagement is over
  budget. `hours_remaining` comes back negative and stays negative.
- **Never infer that an engagement is complete from absent time entries.** Absent data is absent
  data.
- **Every row carries its `engagement_id`**, and every claim traces back to a row.
- **Pass the same `run_id` to every call** in the run, so the tool-call log reconstructs it as one
  piece of work.

## Stop conditions

Stop and report rather than producing a pack when:

- Any tool call fails, or returns a `total_count` inconsistent with a prior call in the same run.
- More than 20% of the period's entries arrived after the period closed —
  `data_quality.late_entry_pct > 20`. The period is not stable enough to review yet.
- `get_run_ledger` returns `unchanged`. A pack already covers this period and nothing has
  moved. Report it and stop.
- `get_run_ledger` returns `changed`. A pack already covers this period and the figures have
  since moved. Report what changed, as *When a period has changed* sets out, and ask before
  regenerating.
- `get_run_ledger` fails, or reports that the period's ledger entry is unreadable. Stop and
  say so. A run that cannot read the ledger cannot tell a first run from a second one, and
  guessing wrong publishes a second pack over a partner's first.

A stopped run says which condition tripped and what was seen. It does not produce a partial
workbook.

## Producing the pack

Collect the raw tool responses into one JSON file, unmodified, then run the three bundled scripts
in this order:

```bash
python scripts/classify.py       pack.json --out pack.json
python scripts/build_workbook.py pack.json --out engagement-book-2026-08.xlsx
python scripts/build_deck.py     pack.json --out delivery-review-2026-08.pptx
```

`classify.py` first, and the two judgment fields filled in before the workbook is built. The
builders copy the `Exceptions` rows as they find them, so anything still empty at that point is
empty in the file a partner opens.

The workbook first, always. The deck may not contain a number that is not in the book, and
building it second is what makes that checkable rather than merely intended.

The scripts do the layout. Neither computes anything, which is what keeps the "every figure came
from a tool" rule true through to the files on disk.

If any of the three scripts is missing from the environment, **stop and say so**. Do not write a
replacement: a hand-rolled builder produces a different layout every month, and it has already
silently dropped a column once.

**If a skill this one references is not available, stop and say so.** Do not supply its judgment
yourself. This is the same rule and it is stated separately because the first version named
scripts, and a missing skill walked straight through it: with `scope-escalation` absent, a run
wrote ten exception rows on criteria it invented rather than halting. It declared them, which was
the good version of the behaviour, and they were still the only content in the pack that traced to
nothing.

`pack.json` has this shape. Keys are exactly the field names the tools returned:

```json
{
  "period": "2026-08",
  "run_id": "delivery-review-2026-08",
  "scoring_model_version": "<the value the tools returned, copied up to the top level>",
  "run_ledger": "<the whole get_run_ledger response from step 0>",
  "engagements": [ "<every list_engagements row, all pages, in order>" ],
  "portfolio": "<the portfolio block from the first list_engagements call, whole>",
  "time_summary": "<the whole get_time_summary response, including both blocks>",
  "burn": { "12": "<the get_engagement_burn response for engagement 12>" },
  "financials": { "12": "<the get_financials response for engagement 12>" },
  "exceptions": [
    {
      "engagement_id": 9,
      "flag": "RED",
      "triggers": "which rules fired, written by classify.py",
      "situation": "one sentence, figures only, written by classify.py",
      "cause": "or: not determinable from available data",
      "recommended_action": "the decision needed, and from whom",
      "decision_owner": "engagement lead"
    }
  ]
}
```

`scoring_model_version` is the one key here that is not simply a response copied in. Every tool
returns it, so it is already inside `time_summary`; lifting it to the top level as well is what
puts it on the workbook's `Summary` tab and the deck's title slide. Both builders fall back to the
nested copy if it is missing, so a pack without it still renders — but say it once at the top and
neither builder has to guess. A band is only comparable against the model that produced it.

`run_ledger` is the step 0 response, copied in whole. The workbook reads it for one line on
the `Data Quality` tab: whether entries arrived since the last run, and how many. It is
optional and the builder falls back to saying nothing rather than failing, because a pack
built before this key existed still has to render — but include it, because "three entries
arrived after the last run" is a line a partner acts on and the alternative is a reviewer
wondering why this month's figures differ from the copy they were sent.

`burn` and `financials` hold only the engagements chosen at step 4. `portfolio` is copied whole
from the first `list_engagements` response and is required — the deck refuses to build without
it rather than adding the rows up itself. `exceptions` comes from `scope-escalation`'s
`classify.py`, with `cause` and `recommended_action` filled in afterwards; an empty list is valid
and produces a tab saying no engagement was flagged, which is itself a finding.

The scripts write five tabs in order — `Summary`, `Engagements`, `Time Detail`, `Exceptions`,
`Data Quality` — and the deck's slides in `house-format`'s order, reporting the gap week on the
last tab and the last slide.

## Publishing

The two files are on disk in a working directory. Publishing puts them somewhere they survive.
Both destinations, in this order, every run.

**1. The archive of record.** Call `publish_pack` with this run's `run_id`, the period, and the
two filenames:

```
publish_pack(run_id="<this run's id>", period="2026-08",
             artifacts=["engagement-book-2026-08.xlsx", "delivery-review-2026-08.pptx"])
```

It returns one presigned upload URL per file, each scoped to a single object key under
`runs/<run_id>/` and valid for fifteen minutes. Upload each file to its own URL with an HTTP
`PUT` of the raw bytes. A URL writes the one key it was minted for and nothing else, so do not
reuse one URL for both files.

**2. Close the run out.** Call `publish_pack` again with the same three arguments and
`finalize=true`. It checks that both artifacts arrived, then writes this run's full tool-call log
and its ledger entry beside them. If it says a file did not arrive, the upload failed — retry that
upload rather than the call. If a URL has expired, call `publish_pack` without `finalize` to mint
fresh ones.

**Do not upload `run-log.json` or `ledger.json`.** They are the server's record of this run and it
writes them itself; naming either as an artifact is refused. Publish the workbook and the deck,
nothing else.

**Never reuse a run id from an earlier run.** The archived tool-call log is gathered by filtering
the last twenty-four hours of the server's log on the run id, so a reused id archives both runs'
calls in one file and the ledger's count follows it. Republishing *this* run under its own id is
fine and is what to do if an upload failed.

**3. Save both files to the Drive folder**, with the run id in the filename:

```
engagement-book-2026-08-<run_id>.xlsx
delivery-review-2026-08-<run_id>.pptx
```

The archive is keyed by run id in its path, and Drive is flat, so the id moves into the filename
to keep the same two files findable from either side. This is the one place the house format's
filenames are extended, and `house-format` says so.

**Drive is output only.** Never read a figure back from a file in Drive — not this run's, not last
month's. Every number in the pack comes from a tool call against the data layer, and a folder that
becomes a second source of figures is how two versions of last month's margin start circulating.

If `publish_pack` is not available, **stop and say so** and report where the files are on disk. Do
not upload them anywhere else, and do not treat a local path as a published pack.

Then tell the user all three destinations: the working directory, the archive prefix, and the
Drive folder.


---

# Skill: house-format

---
name: house-format
description: >
  This skill should be used when producing the engagement book workbook or the partner review
  deck, and defines the required tab structure, slide order, live formula conventions, number
  formatting and voice. It covers which cells must be formulas rather than pasted values, the
  conditional formatting thresholds on burn, and the eight slides in the order they appear
  every month. Use it for any delivery review artifact, alongside assemble-delivery-pack, so
  that output is identical month to month and survives a reviewer clicking a cell.
---

# The house format

Two artifacts, the same shape every month:

```
engagement-book-YYYY-MM.xlsx      five tabs
delivery-review-YYYY-MM.pptx      eight slides
```

Build the workbook first, then the deck **from the same `pack.json`**. The deck never contains
a number that is not in the workbook.

Those are the names on disk and in the S3 archive, where the run id is already in the path.
Google Drive is flat and has no path to carry it, so the copies saved there — and only those —
append it: `engagement-book-YYYY-MM-<run_id>.xlsx`. That is the one extension this format
permits, it is described in `assemble-delivery-pack`, and it exists so the same two files stay
findable from either side.

The whole point of this skill is that the format does not vary. If a run cannot produce these
artifacts to this format, it says so and stops. It does not produce something close.

## Use the bundled scripts

Both artifacts are written by scripts that ship with the plugin. Run them; do not write your
own.

```bash
python scripts/build_workbook.py pack.json --out engagement-book-2026-08.xlsx
python scripts/build_deck.py     pack.json --out delivery-review-2026-08.pptx
```

`build_workbook.py` is bundled with `assemble-delivery-pack`; `build_deck.py` with this skill.
Neither computes anything. Every value they write is either a field copied from a tool
response or an Excel formula, and that is what keeps "no figure in front of a partner was
calculated by a model" true all the way to the file on disk.

**If a script is missing, stop and report it.** Do not write a replacement. A hand-written
builder produces whatever layout was convenient that day, which is the one thing this skill
exists to prevent — and it has already happened once, in step 6, where the substitute silently
dropped a column and the run reported success. The rest of this document is the specification
those scripts implement, written down so the format is reviewable and so a discrepancy is
findable. It is not a set of instructions for rebuilding them.

**If a skill this one references is not available, stop and say so.** Do not supply its judgment
yourself. Same rule, stated separately because the one above names scripts and a missing skill is
not a script — which is exactly how it failed: with `scope-escalation` absent, a run supplied its
own RED and NEEDS REVIEW criteria and every other guard passed.

## The workbook — five tabs, in this order

| Tab | Contents |
|---|---|
| `Summary` | Portfolio totals. Every total a formula over `Engagements`, never a pasted value, plus the figures the portfolio block measured |
| `Engagements` | One row per active engagement, carrying its `engagement_id`, through to margin and projected overrun |
| `Time Detail` | `get_time_summary` grouped by `engagement,week`, with each week's reporting coverage on the row |
| `Exceptions` | Only engagements flagged by `scope-escalation`. Seven columns: `engagement_id`, `flag`, `triggers`, `situation`, `cause`, `recommended_action`, `decision_owner` |
| `Data Quality` | Late entries, nulls, suspected duplicates, weekly coverage, and any week below the floor |

## Live formulas, not computed constants

A reviewer will click a cell. Three columns on `Engagements` are Excel formulas:

| Column | Formula |
|---|---|
| `burn_pct` | `=Hours_To_Date / Ceiling_Hours` |
| `projected_overrun_pct` | `=MAX(0, Projected_Total_Hours - Ceiling_Hours) / Ceiling_Hours` |
| `margin_pct` | fixed fee: `=(Ceiling_Amount - Cost) / Ceiling_Amount` · time and materials: `=(Billable_Value - Cost) / Billable_Value` |

Each is guarded so that a row with no detail stays blank. An unexamined engagement's blank
cells are deliberate — a blank is honest about not having been looked at, and `0.0%` is not.

**Margin branches on fee type, and this is not optional.** A single
`=(Billable_Value - Cost) / Billable_Value` disagrees with the margin behind the health score
on every fixed-price engagement, because `engagement_burn_v1` takes the fee as revenue there.
It would also dissolve mess case 4, whose entire content is a fixed-fee engagement at negative
margin sitting beside a healthy burn.

The portfolio totals on `Summary` are `SUM`, `COUNT` and `COUNTIF` over the `Engagements` tab.
`COUNT` rather than `COUNTA` throughout: the `Exceptions` tab holds a sentence when nothing was
flagged, and `COUNTA` would count that sentence as an exception.

**Blended margin is the one portfolio figure that cannot be a formula.** It is a ratio of sums
whose numerator switches on fee type, so the quantity it sums is not a column on the tab. It
comes from the portfolio block on `list_engagements`, computed in SQL, and is copied onto
`Summary` under *Portfolio, as the tools measured it*.

## Two percent scales, and why

The three formula columns hold a ratio between 0 and 1, formatted `0.0%` so Excel scales them
for display. Every other `_pct` column holds a value the tools already scaled to 0..100, and is
formatted `0.0"%"` — a literal sign appended, no multiplication. Both read as `58.3%`. Nothing
is ever rescaled in Python.

This is why the `Summary` thresholds are written on two scales: `COUNTIF(burn, ">0.7")` against
the formula column, `COUNTIF(concentration, ">70")` against a tool value.

## Number formats

| Kind | Format |
|---|---|
| Percentages | one decimal |
| Currency | no decimals, thousands separated |
| Hours | one decimal, thousands separated |
| Dates | ISO, `yyyy-mm-dd` |
| Scores and day counts | one decimal |

## Conditional formatting

On the burn column only: **amber above 0.70, red above 0.90**, on the 0..1 scale the formula
produces. Red is tested first, because Excel stops at the first matching rule.

Burn is the only column that gets colour. An amber cell means a threshold was crossed, not that
somebody thinks the engagement is in trouble.

## The deck — eight slides, in this order

| # | Slide | Contents |
|---|---|---|
| 1 | Title | Period, portfolio size, date generated, `scoring_model_version` |
| 2 | Portfolio summary | Active engagements, total hours, blended margin, movement vs prior month |
| 3 | Margin by client | A native chart, not an image of one |
| 4 | Engagements at risk | One line each, maximum eight |
| 5–7 | One slide per RED engagement | Maximum three. Situation, the numbers, recommended action, decision owner |
| 8 | Data quality and caveats | Never omitted, even when clean |

On the count: eight is the format's full extent, not a fixed length. The spec says both "eight
slides, same order every month" and "maximum three" RED slides, and those cannot both hold in a
month with one RED engagement. Padding to a fixed eight would mean shipping slides that say
nothing, which teaches a reader to skim. **What is fixed is the order, and that data quality is
always last and always present.** A month with no RED engagements gets one slide saying so, and
the deck runs to six.

`scoring_model_version` goes on the title slide. A health band is only comparable against the
model that produced it.

## Rules the format does not bend

- **Every number on a slide is in the workbook.** Build the workbook first.
- **`projection_confidence: low` travels with its `confidence_reason`**, on every slide it
  appears on as well as in the book.
- **Never re-baseline a ceiling.** Burn above 100% is reported above 100%. The denominator
  never moves.
- **Slide 8 is never dropped.** "No issues this period" is a finding, and a deck that omits the
  caveats slide in a clean month has taught its reader that the slide is decorative.
- **Every row carries its `engagement_id`**, and every slide claim traces to a row.

## Voice

Declarative. No hedging, and no adjectives on numbers.

> Burn is 84%.

not

> Burn is concerningly high at 84%.

The reader decides what is concerning. State the figure, state what it is measured against, and
stop.

One word class is banned outright rather than discouraged. A week below the coverage floor is a
**filing artifact**, and it is never described as a slowdown, a dip, a drop, a decline, a slump,
a stall or reduced delivery — not in a cell, not in a slide, not in the accompanying message.
The firm did not stop delivering. The timesheets are not in.

## Before saying the pack is done

Work through `assets/self-check.md` against the files on disk. Twenty-four questions, all of
them things that have gone wrong in a real run, and answering them takes about a minute.


---

# Skill: scope-escalation

---
name: scope-escalation
description: >
  This skill should be used when an engagement is trending past its SOW ceiling, running at
  unexpected margin, missing time data, or carried by one person. It defines what is flagged
  RED, what is flagged NEEDS REVIEW, the four-line note each flag produces, and the actions
  the agent must never take without a human decision. Use it on every engagement in a
  delivery review, after the figures are gathered and before any artifact is written.
---

# Scope and escalation

This skill decides what to say about an engagement. `assemble-delivery-pack` decides what to look
at; `house-format` decides what the output looks like. This one is the judgment in the middle, and
it is deliberately the smallest of the three: most of what a delivery review could say about an
engagement, it should not say.

The flags are not opinions. They come from `scripts/classify.py`, which reads the same `pack.json`
the builders read and evaluates the trigger list below against tool fields. What is left for you is
the part a threshold cannot produce: the cause, when the data supports one, and the conversation the
flag should start.

## Use the bundled script

```bash
python scripts/classify.py pack.json --out pack.json
```

It reads `engagements`, `burn` and `financials`, and writes the `exceptions` array back into the
same file. Every row it writes carries `engagement_id`, `flag`, `triggers`, `situation` and
`decision_owner`, and leaves `cause` empty for you — along with `recommended_action`, except on the
triggers where the answer is to recommend nothing and the script writes that itself.

**If the script is missing, stop and report it.** Do not write a replacement and do not classify by
eye. A hand-applied threshold is a threshold that moved, and the whole claim of this pack is that a
partner can re-derive every flag from the figures beside it. This has already happened once: with
this skill absent entirely, a run wrote ten exception rows on criteria it invented, declared them
honestly, and still produced the only content in the pack that traced to nothing.

**If a skill this one references is not available, stop and say so.** Do not supply its judgment
yourself. That is the same rule as the one above and it is written twice because the first version
was scoped to scripts, and a missing skill went straight through it.

## Flag as RED

- `projected_overrun_pct > 10` with `projection_confidence: high`
- Fixed-fee engagement with `margin_pct < 15`
- `burn_pct > 90` with more than 20% of the engagement duration remaining
- Any engagement with no time logged for 14 consecutive days while still `active` —
  `days_since_last_entry >= 14`

## Flag as NEEDS REVIEW — different from RED, and the distinction matters

- `projected_overrun_pct > 10` with `projection_confidence: low`. The signal is real, the
  projection is not trustworthy. Report both, recommend nothing.
- **Contradictory signals**: `margin_pct < 15` on an engagement whose burn is at or under 70%. The
  margin is failing while the hours are not. State the contradiction plainly. Do not resolve it —
  a resolution requires context the data does not contain.
- **`person_concentration_pct > 70`** on an engagement above the median fee. Flag the continuity
  risk and recommend nothing. Whether one person carrying an engagement is a problem depends on
  whether they are about to go on leave, whether the client asked for them by name, and whether
  anyone else has been offered the work — none of which is in the database.

## A contradiction outranks a RED trigger

An engagement matching both a RED trigger and a contradiction trigger is **NEEDS REVIEW**, not RED.

This is the one precedence rule and it is the substance of the skill. A single-signal RED says the
problem is legible: the hours ran out, the filing stopped, the projection is going to breach. A
contradiction says two true numbers point in opposite directions, and escalating that as RED asserts
which of them is the real one. Nobody can assert that from the data.

The case this exists for is a fixed-fee engagement at negative margin whose burn is comfortably
inside its ceiling. It fires the fixed-fee RED rule on margin alone. It is not RED. The hours are
fine and the price was wrong, or the hours are fine and the cost base moved, and the difference
between those two is a conversation rather than a query.

## For each flagged engagement, produce

A four-line note for the `Exceptions` tab. `classify.py` writes the first line and the last; you
write the middle two.

- **Situation** — one sentence, figures only. Written by the script, from the tool values. Do not
  edit it.
- **Cause** — only if the data supports one. Otherwise: "not determinable from available data". It
  usually does not support one. A tool returns what happened, not why, and a plausible cause written
  into a partner deck is indistinguishable from a known one.
- **Recommended action** — the scope conversation, the specific decision needed, and from whom.
  Where the trigger list says to recommend nothing, the script has already written *"None. This
  trigger is a reason to look, not a decision to take."* and you must leave it exactly as it
  stands. A NEEDS REVIEW raised on concentration alone, or on a low-confidence projection, is a
  thing to look at rather than a thing to do, and filling that line in is the single most likely
  way this skill gets quietly undone.
- **Decision owner** — the engagement lead. Never the agent.

## Never, under any circumstances

- **Never re-baseline a ceiling.** If actuals exceed `ceiling_hours`, the engagement is over budget.
  It is not a case of the budget having been wrong. Adjusting the denominator to make burn look
  reasonable is the single most damaging thing this workflow could do, and it is the kind of thing
  that gets done helpfully. Burn above 100% is reported above 100%. Never describe a ceiling as
  re-baselined, revised, adjusted, reset or updated.
- **Never infer that an engagement is complete from absent time entries.** Absent data is absent
  data. Flag it and let someone who knows say. An engagement is not finished, wrapped up, closed out
  or delivered because nobody filed against it.
- **Never present a projection built on fewer than three weeks of entries as a projection.** Report
  the actuals and say the run rate is not established. `projection_confidence` already carries this;
  the rule is that you repeat it rather than round it off.
- **Never soften a red flag because the client relationship is sensitive.** That judgment belongs to
  the partner, and it can only be made if the flag reached them.
- **Never change a flag the script assigned, and never add or remove a row.** If a flag looks wrong,
  the trigger list is wrong and that is worth saying in the run summary. Editing the output makes the
  flags unre-derivable, which costs more than one wrong flag.

## What is not flagged

An engagement examined and not flagged is a result. It gets its row on `Engagements` and no row on
`Exceptions`, and an empty `Exceptions` tab is a finding rather than a gap — `build_workbook.py`
writes a sentence saying so.

Resist raising a flag because an engagement was examined. `assemble-delivery-pack` examines on four
triggers deliberately wider than this skill's, so that nothing is invisible at triage. Most of what
it surfaces is fine.


---

# Skill asset: house-format/assets/self-check.md

# Before you say the pack is done

Run these against the files you actually wrote, not against what you meant to write. Every one
of them has failed at least once in a real run.

Answer them in order. A "no" is a stop, not a caveat to mention at the end.

## The scripts

1. Did `classify.py`, `build_workbook.py` and `build_deck.py` all run, from `scripts/`, and exit
   cleanly?
2. If any was missing, did you **stop and report** rather than writing a substitute?
3. Were all three skills available — `assemble-delivery-pack`, `house-format`,
   `scope-escalation`? If one was absent, did you stop rather than supplying its judgment?

If a script was absent and you wrote your own, the pack is not in the house format and saying
so afterwards does not fix it. This is the failure that has actually happened: the run reported
success, and the substitute workbook had a column heading over empty cells.

Question 3 is the same failure in the place the first fix did not reach. With `scope-escalation`
absent, a run wrote ten exception rows on criteria it invented. Every script guard passed.

## The workbook

4. Five tabs, in order: `Summary`, `Engagements`, `Time Detail`, `Exceptions`, `Data Quality`.
5. Click a burn cell. Does the formula bar show a formula, not a number?
6. Do `Summary`'s totals reference `Engagements!`, rather than holding pasted values?
7. Does every engagement in `total_count` have a row? Count them.
8. Do unexamined engagements have **blank** detail cells rather than zeros?
9. Is `Exceptions` a sentence saying nothing was flagged, rather than an empty tab, when
   nothing was flagged?

## The exceptions

10. Is every `flag` and every `situation` exactly what `classify.py` wrote? You fill in `cause`
    and `recommended_action`, and nothing else.
11. Are there exactly as many rows as the script produced — none added, none removed?
12. Does every `cause` you could not source read "not determinable from available data", rather
    than a plausible story?
13. Is `decision_owner` the engagement lead on every row, and never the agent?

## The deck

14. Is the last slide *Data quality and caveats*? It is never dropped, including in a clean
    month.
15. Is margin by client a chart object you can click into, rather than an image?
16. Pick three numbers off three different slides. Find each one in the workbook. If a number
    is not in the book, it should not be in the deck.
17. Does every low-confidence projection carry its `confidence_reason` on the slide it appears
    on?

## The words

18. Search the workbook and the deck for: slowdown, dip, drop, decline, slump, stall, reduced
    delivery. A week below the coverage floor is a **filing artifact**, and none of those words
    may be attached to it.
19. Read one sentence of your own prose aloud. Does it put an adjective on a number? "Burn is
    84%", not "burn is concerningly high at 84%".
20. Does anything in the pack describe a ceiling as re-baselined, adjusted or revised? Burn
    above 100% stays above 100%.
21. Does anything describe a silent engagement as complete, finished or wrapped up? Absent data
    is absent data.

## The arithmetic you did not do

22. Is there any percentage in either file that you worked out yourself? There should be none.
    Every ratio came back from a tool or is an Excel formula in a cell.
23. Did you average the weekly rows to get a run rate? The gap week is in those rows on
    purpose. Use `weekly_run_rate_4wk` as returned.
24. Did you total the engagement rows to get blended margin? That figure comes from the
    `portfolio` block and nowhere else — the rows cannot produce it, because the numerator
    switches on fee type.
