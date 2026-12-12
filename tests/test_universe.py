"""Point-in-time index membership (P0-06): the pinned download, the build and `universe()`.

Every constituent below is made up. The files are written in the dataset's own CSV layouts.
The leakage tests plant a future change or a removed name and check the answer for an earlier
date cannot move; each fails if `members_on` / `universe` is made to see the future.
"""

import hashlib
import json
import os
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from qp.data import universe as universe_function
from qp.data import universe_membership as um

REV = "c" * 40
NOW = datetime(2026, 12, 12, 6, 0, tzinfo=UTC)
D = date

INTERVAL_HEADER = "current_symbol,symbol_at_entry,start,end,company,start_is_index_start"
SNAPSHOT_HEADER = "date,symbol,current_symbol,isin,company,is_extra"
CHANGE_HEADER = (
    "effective_date,action,symbol,current_symbol,isin,company,source_url_or_file,notes,"
    "event_kind,bse_code"
)
RENAME_HEADER = "old_symbol,new_symbol,effective_date,type,company_or_note,source"

# A made-up NIFTY50 history. AAA and BBB start in the index; CCC replaces BBB on 2020-06-01
# (BBB is then delisted); AAA is renamed AAANEW on 2021-01-04; DDD is a zero-price demerger
# dummy from 2022-03-01 to 2022-04-01.
INTERVALS_50 = [
    "AAANEW,AAA,2015-01-01,,Aaa Ltd,True",
    "BBB,BBB,2015-01-01,2020-06-01,Bbb Ltd,True",
    "CCC,CCC,2020-06-01,,Ccc Ltd,False",
    "DDD,DUMMYDDD,2022-03-01,2022-04-01,Ddd spun off,False",
]
SNAPSHOTS_50 = [
    "2015-01-31,AAA,AAANEW,INE000000001,Aaa Ltd,False",
    "2015-01-31,BBB,BBB,INE000000002,Bbb Ltd,False",
    "2020-06-30,AAA,AAANEW,INE000000001,Aaa Ltd,False",
    "2020-06-30,CCC,CCC,INE000000003,Ccc Ltd,False",
    "2021-01-31,AAANEW,AAANEW,INE000000001,Aaa Ltd,False",
    "2021-01-31,CCC,CCC,INE000000003,Ccc Ltd,False",
    "2022-03-31,AAANEW,AAANEW,INE000000001,Aaa Ltd,False",
    "2022-03-31,CCC,CCC,INE000000003,Ccc Ltd,False",
    "2022-03-31,DUMMYDDD,DDD,INE000000004,Ddd spun off,True",
]
CHANGES_50 = [
    "2020-06-01,remove,BBB,BBB,INE000000002,Bbb Ltd,https://x/ind_prs15052020.pdf,n,review,",
    "2020-06-01,add,CCC,CCC,INE000000003,Ccc Ltd,https://x/ind_prs15052020.pdf,n,review,",
    "2022-03-01,add,DUMMYDDD,DDD,INE000000004,Ddd,manual/dummies.csv,n,demerger dummy,",
    "2022-04-01,remove,DUMMYDDD,DDD,INE000000004,Ddd,manual/dummies.csv,n,demerger dummy,",
]
RENAMES = ["AAA,AAANEW,2021-01-04,symbol change,Aaa Ltd,NSE symbolchange.csv"]


def source_files(
    intervals: list[str] | None = None,
    snapshots: list[str] | None = None,
    changes: list[str] | None = None,
    *,
    end: str = "2026-12-02",
) -> dict[str, bytes]:
    """The dataset's files for a one-index (NIFTY50) fake, keyed by repository path."""
    report = {"NIFTY50": {"start": "2015-01-01", "end": end, "issues": [], "count_fail": []}}
    text = {
        "broad/intervals/NIFTY50.csv": [INTERVAL_HEADER, *(intervals or INTERVALS_50)],
        "broad/snapshots/NIFTY50.csv": [SNAPSHOT_HEADER, *(snapshots or SNAPSHOTS_50)],
        "broad/changes/NIFTY50.csv": [CHANGE_HEADER, *(changes or CHANGES_50)],
        "symbol_renames.csv": [RENAME_HEADER, *RENAMES],
    }
    files = {path: ("\n".join(lines) + "\n").encode() for path, lines in text.items()}
    files["build_report.json"] = json.dumps(report).encode()
    files["LICENSE"] = b"MIT License\n"
    return files


class FakeTransport:
    def __init__(self, files: dict[str, bytes], *, wrong_blob: str | None = None) -> None:
        self.files = files
        self.downloads: list[str] = []
        tree = []
        for path, content in files.items():
            blob = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()  # noqa: S324
            tree.append(
                {"path": path, "type": "blob", "sha": "0" * 40 if path == wrong_blob else blob}
            )
        self.json = {
            um.COMMIT_API: {"sha": REV},
            um.TREE_API.format(revision=REV): {"tree": tree, "truncated": False},
        }

    def get_json(self, url: str) -> Any:
        return self.json[url]

    def download(self, url: str, destination: Path) -> tuple[str, int]:
        self.downloads.append(url)
        content = self.files[url.removeprefix(um.RAW_URL.format(revision=REV, path=""))]
        destination.write_bytes(content)
        return hashlib.sha256(content).hexdigest(), len(content)


def built(tmp_path: Path, files: dict[str, bytes] | None = None) -> Path:
    """Download the fake dataset into a data dir and build the table."""
    files = files or source_files()
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 2)})
    return tmp_path


# --- download ----------------------------------------------------------------------------------


def test_download_is_pinned_hashed_and_recorded(tmp_path: Path) -> None:
    files = source_files()
    transport = FakeTransport(files)
    folder = um.download_membership(tmp_path, transport, now=NOW, paths=list(files))
    assert folder == tmp_path / "raw" / "third_party" / "marketcalls" / REV
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["source"] == "marketcalls"
    assert manifest["revision"] == REV
    assert manifest["retrieved_at"] == NOW.isoformat()
    assert manifest["license"] == "MIT"
    entry = next(f for f in manifest["files"] if f["path"] == "symbol_renames.csv")
    assert entry["sha256"] == hashlib.sha256(files["symbol_renames.csv"]).hexdigest()
    assert all(url.startswith("https://") and REV in url for url in transport.downloads)
    assert (folder / "broad" / "intervals" / "NIFTY50.csv").read_bytes() == files[
        "broad/intervals/NIFTY50.csv"
    ]


def test_download_refuses_a_file_whose_git_hash_differs(tmp_path: Path) -> None:
    files = source_files()
    transport = FakeTransport(files, wrong_blob="symbol_renames.csv")
    with pytest.raises(um.UniverseError, match=r"symbol_renames\.csv"):
        um.download_membership(tmp_path, transport, now=NOW, paths=list(files))
    assert not list(tmp_path.rglob("manifest.json"))


def test_a_complete_download_is_not_fetched_again(tmp_path: Path) -> None:
    files = source_files()
    transport = FakeTransport(files)
    um.download_membership(tmp_path, transport, now=NOW, paths=list(files))
    count = len(transport.downloads)
    um.download_membership(tmp_path, transport, now=NOW, paths=list(files))
    assert len(transport.downloads) == count


# --- build -------------------------------------------------------------------------------------


def test_build_splits_a_spell_at_a_ticker_rename_and_keeps_the_delisted_name(
    tmp_path: Path,
) -> None:
    built(tmp_path)
    table = pl.read_parquet(tmp_path / "reference" / "universe_membership.parquet")
    assert table.columns[:4] == ["index", "symbol", "from_date", "to_date"]
    rows = {(r["symbol"], r["from_date"], r["to_date"]) for r in table.to_dicts()}
    assert ("AAA", D(2015, 1, 1), D(2021, 1, 4)) in rows  # as traded then
    assert ("AAANEW", D(2021, 1, 4), None) in rows
    assert ("BBB", D(2015, 1, 1), D(2020, 6, 1)) in rows  # removed name stays, with its exit
    row = table.filter(pl.col("symbol") == "DUMMYDDD").row(0, named=True)
    assert row["is_extra"] is True
    assert {"source", "revision", "retrieved_at"} <= set(table.columns)
    assert set(table["source"]) == {"marketcalls"}


def test_build_refuses_a_table_that_disagrees_with_the_datasets_own_month_end_lists(
    tmp_path: Path,
) -> None:
    wrong = [*SNAPSHOTS_50, "2021-06-30,ZZZ,ZZZ,INE000000009,Zzz Ltd,False"]
    files = source_files(snapshots=wrong)
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    with pytest.raises(um.UniverseError, match="2021-06-30"):
        um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 2)})
    assert not (tmp_path / "reference" / "universe_membership.parquet").exists()


def test_build_refuses_a_spell_boundary_with_no_change_notice(tmp_path: Path) -> None:
    files = source_files(changes=CHANGES_50[2:])  # the 2020-06-01 notice is missing
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    with pytest.raises(um.UniverseError, match="2020-06-01"):
        um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 2)})


def test_build_refuses_when_the_dataset_reports_issues(tmp_path: Path) -> None:
    files = source_files()
    report = json.loads(files["build_report.json"])
    report["NIFTY50"]["issues"] = ["rollback inconsistency"]
    files["build_report.json"] = json.dumps(report).encode()
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    with pytest.raises(um.UniverseError, match="rollback"):
        um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 2)})


# --- universe() --------------------------------------------------------------------------------


def test_universe_returns_the_members_of_that_date(tmp_path: Path) -> None:
    built(tmp_path)
    assert universe_function("NIFTY_50", D(2018, 5, 1), data_dir=tmp_path) == ["AAA", "BBB"]
    assert universe_function("NIFTY_50", D(2021, 1, 4), data_dir=tmp_path) == ["AAANEW", "CCC"]
    # the demerger dummy is not a tradable stock: hidden unless asked for
    assert universe_function("NIFTY_50", D(2022, 3, 15), data_dir=tmp_path) == ["AAANEW", "CCC"]
    assert universe_function("NIFTY_50", D(2022, 3, 15), data_dir=tmp_path, include_extra=True) == [
        "AAANEW",
        "CCC",
        "DUMMYDDD",
    ]


def test_universe_refuses_dates_and_indices_it_has_no_data_for(tmp_path: Path) -> None:
    built(tmp_path)
    with pytest.raises(um.UniverseError, match="before"):
        universe_function("NIFTY_50", D(2014, 12, 31), data_dir=tmp_path)
    # past the dataset's last day; allow_holdout so this tests coverage, not the holdout guard
    with pytest.raises(um.UniverseError, match="after"):
        universe_function("NIFTY_50", D(2026, 12, 3), data_dir=tmp_path, allow_holdout=True)
    with pytest.raises(um.UniverseError, match="NIFTY_200"):
        universe_function("NIFTY_200", D(2020, 1, 1), data_dir=tmp_path)


def test_universe_without_a_built_table_says_how_to_build_it(tmp_path: Path) -> None:
    with pytest.raises(um.UniverseError, match="qp data universe"):
        universe_function("NIFTY_50", D(2020, 1, 1), data_dir=tmp_path)


def test_universe_member_count_matches_nominal_size_except_documented_extras(
    tmp_path: Path,
) -> None:
    """The made-up index has nominal size 2 on every date; the dummy is the documented extra."""
    built(tmp_path)
    table, _ = um.load_membership(tmp_path)
    rng = random.Random(7)  # noqa: S311
    for _ in range(20):
        day = D(2015, 1, 1) + timedelta(days=rng.randrange(0, 4000))
        assert len(um.members_on(table, "NIFTY_50", day)) == 2, day
        extras = len(um.members_on(table, "NIFTY_50", day, include_extra=True)) - 2
        assert extras in (0, 1)


def test_build_refuses_a_spell_edge_that_is_another_stocks_notice_date(tmp_path: Path) -> None:
    """CCC joins on 2020-06-01 in the spell, but only BBB's removal is noticed on that date."""
    files = source_files(changes=[CHANGES_50[0], *CHANGES_50[2:]])
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    with pytest.raises(um.UniverseError, match="CCC"):
        um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 2)})


def test_build_refuses_a_day_with_the_wrong_member_count(tmp_path: Path) -> None:
    files = source_files()
    um.download_membership(tmp_path, FakeTransport(files), now=NOW, paths=list(files))
    with pytest.raises(um.UniverseError, match="expected 3"):
        um.build_membership(tmp_path, now=NOW, indices={"NIFTY_50": ("NIFTY50", 3)})


def test_a_rename_on_the_spell_start_date_uses_the_new_ticker() -> None:
    chain = um._rename_chain({"OLD": [(D(2020, 1, 1), "NEW")]}, "OLD", D(2020, 1, 1), None)
    assert chain == [("NEW", D(2020, 1, 1), None)]


# --- leakage: point-in-time ----------------------------------------------------------------------


def synthetic_table() -> pl.DataFrame:
    """OLD leaves 2020-01-01; NEW joins 2020-01-01; GONE is a delisted name that left in 2018;
    LATE joins in 2030 (a future change)."""
    spells = [
        ("OLD", D(2015, 1, 1), D(2020, 1, 1)),
        ("GONE", D(2015, 1, 1), D(2018, 6, 1)),
        ("STAY", D(2015, 1, 1), None),
        ("NEW", D(2020, 1, 1), None),
        ("LATE", D(2030, 1, 1), None),
    ]
    return pl.DataFrame(
        {
            "index": ["I"] * len(spells),
            "symbol": [s[0] for s in spells],
            "from_date": [s[1] for s in spells],
            "to_date": [s[2] for s in spells],
            "is_extra": [False] * len(spells),
        },
        schema_overrides={"to_date": pl.Date},
    )


@pytest.mark.leakage
def test_a_stock_joins_on_its_effective_date_and_not_a_day_before() -> None:
    table = synthetic_table()
    assert "NEW" not in um.members_on(table, "I", D(2019, 12, 31))
    assert "NEW" in um.members_on(table, "I", D(2020, 1, 1))
    assert "LATE" not in um.members_on(table, "I", D(2029, 12, 31))


@pytest.mark.leakage
def test_a_stock_that_left_is_present_before_its_exit_and_gone_from_it() -> None:
    table = synthetic_table()
    assert "OLD" in um.members_on(table, "I", D(2019, 12, 31))  # still in the day before
    assert "OLD" not in um.members_on(table, "I", D(2020, 1, 1))  # exit date is not a member day
    assert "GONE" in um.members_on(table, "I", D(2018, 5, 31))  # survivorship: delisted name kept
    assert "GONE" not in um.members_on(table, "I", D(2018, 6, 1))


@pytest.mark.leakage
def test_truncating_the_table_after_t_changes_nothing_at_or_before_t() -> None:
    """Truncation invariance: drop every spell that starts after t; t and earlier must not move."""
    table = synthetic_table()
    for t in [D(2015, 1, 1), D(2017, 12, 31), D(2018, 6, 1), D(2019, 12, 31), D(2020, 1, 1)]:
        truncated = table.filter(pl.col("from_date") <= t)
        for day in [t, t - timedelta(days=1), t - timedelta(days=400)]:
            assert um.members_on(truncated, "I", day) == um.members_on(table, "I", day), (t, day)


@pytest.mark.leakage
def test_poisoning_every_row_after_t_does_not_move_the_answer_at_t() -> None:
    table = synthetic_table()
    t = D(2019, 6, 30)
    poison = pl.DataFrame(
        {
            "index": ["I"] * 3,
            "symbol": ["POISON1", "POISON2", "POISON3"],
            "from_date": [t + timedelta(days=1), D(2025, 1, 1), D(2040, 1, 1)],
            "to_date": [None, D(2026, 1, 1), None],
            "is_extra": [False] * 3,
        },
        schema_overrides={"to_date": pl.Date},
    )
    poisoned = pl.concat([table, poison])
    assert um.members_on(poisoned, "I", t) == um.members_on(table, "I", t)
    assert not any(s.startswith("POISON") for s in um.members_on(poisoned, "I", t))


@pytest.mark.leakage
def test_a_rebuild_with_a_later_change_does_not_alter_earlier_dates(tmp_path: Path) -> None:
    """Add a later swap (CCC out, EEE in on 2024-01-01) to the source: dates before it are
    identical, as if the swap had not yet been announced."""
    before = built(tmp_path / "a")
    later = [
        "AAANEW,AAA,2015-01-01,,Aaa Ltd,True",
        "BBB,BBB,2015-01-01,2020-06-01,Bbb Ltd,True",
        "CCC,CCC,2020-06-01,2024-01-01,Ccc Ltd,False",
        "EEE,EEE,2024-01-01,,Eee Ltd,False",
        "DDD,DUMMYDDD,2022-03-01,2022-04-01,Ddd spun off,False",
    ]
    extra_changes = [
        "2024-01-01,remove,CCC,CCC,INE000000003,Ccc Ltd,https://x/ind_prs01122023.pdf,n,review,",
        "2024-01-01,add,EEE,EEE,INE000000005,Eee Ltd,https://x/ind_prs01122023.pdf,n,review,",
    ]
    after = built(
        tmp_path / "b", source_files(intervals=later, changes=[*CHANGES_50, *extra_changes])
    )
    for day in [D(2015, 6, 1), D(2020, 5, 31), D(2020, 6, 1), D(2022, 3, 15), D(2023, 12, 31)]:
        assert universe_function("NIFTY_50", day, data_dir=before) == universe_function(
            "NIFTY_50", day, data_dir=after
        )
    assert universe_function("NIFTY_50", D(2024, 1, 1), data_dir=after) == ["AAANEW", "EEE"]


# --- real data (skipped when the store is not on this machine) -----------------------------------


def real_data_dir() -> Path:
    value = os.environ.get("QP_DATA_DIR")
    if not value or not (Path(value) / "reference" / "universe_membership.parquet").exists():
        pytest.skip("no built universe_membership table in QP_DATA_DIR")
    return Path(value)


@pytest.mark.parametrize(("index", "size"), [("NIFTY_50", 50), ("NIFTY_100", 100)])
def test_real_member_counts_on_20_random_dates(index: str, size: int) -> None:
    data_dir = real_data_dir()
    table, coverage = um.load_membership(data_dir)
    first, last = coverage[index]["covered_from"], coverage[index]["covered_through"]
    rng = random.Random(20261212)  # noqa: S311
    days = [first + timedelta(days=rng.randrange((last - first).days + 1)) for _ in range(20)]
    for day in days:
        assert len(um.members_on(table, index, day)) == size, (index, day)


# --- leakage: the locked holdout ----------------------------------------------------------------


@pytest.mark.leakage
def test_universe_refuses_a_day_inside_the_locked_holdout(tmp_path: Path) -> None:
    """CLAUDE.md rule 5. The default answer for a holdout day is a refusal, not a list."""
    built(tmp_path)
    locked = um.holdout_start()
    with pytest.raises(um.UniverseError, match="locked holdout"):
        universe_function("NIFTY_50", locked, data_dir=tmp_path)
    with pytest.raises(um.UniverseError, match="locked holdout"):
        universe_function("NIFTY_50", locked + timedelta(days=400), data_dir=tmp_path)


@pytest.mark.leakage
def test_the_day_before_the_holdout_still_answers(tmp_path: Path) -> None:
    """The boundary is inclusive on the holdout side only: the last research day must work."""
    built(tmp_path)
    locked = um.holdout_start()
    assert universe_function("NIFTY_50", locked - timedelta(days=1), data_dir=tmp_path) == [
        "AAANEW",
        "CCC",
    ]


@pytest.mark.leakage
def test_the_holdout_boundary_comes_from_the_gate_config(tmp_path: Path) -> None:
    """Not hard-coded here: move the date in a copy of the gate file and the refusal moves."""
    built(tmp_path)
    looser = tmp_path / "validation.yaml"
    looser.write_text('holdout:\n  start: "2019-01-01"\n', encoding="utf-8")
    assert um.holdout_start(looser) == D(2019, 1, 1)
    with pytest.raises(um.UniverseError, match="2019-01-01"):
        universe_function("NIFTY_50", D(2019, 6, 1), data_dir=tmp_path, validation_config=looser)
    # a day the real gate locks is fine against this looser copy, so the file really is the source
    assert universe_function(
        "NIFTY_50", D(2018, 5, 1), data_dir=tmp_path, validation_config=looser
    ) == ["AAA", "BBB"]


@pytest.mark.leakage
def test_the_holdout_check_runs_before_the_table_is_read(tmp_path: Path) -> None:
    """A holdout day is refused even with no table built, so no holdout row is ever read."""
    with pytest.raises(um.UniverseError, match="locked holdout"):
        universe_function("NIFTY_50", um.holdout_start(), data_dir=tmp_path)


@pytest.mark.leakage
def test_live_and_paper_can_still_ask_for_today(tmp_path: Path) -> None:
    """Trading needs today's members; the way through is explicit and greppable."""
    built(tmp_path)
    assert universe_function("NIFTY_50", D(2026, 12, 1), data_dir=tmp_path, allow_holdout=True) == [
        "AAANEW",
        "CCC",
    ]


def test_a_broken_gate_file_is_a_refusal_not_a_default(tmp_path: Path) -> None:
    """Unreadable or keyless must never silently become "no holdout"."""
    with pytest.raises(um.UniverseError, match="cannot read"):
        um.holdout_start(tmp_path / "nope.yaml")
    keyless = tmp_path / "keyless.yaml"
    keyless.write_text("costs: {}\n", encoding="utf-8")
    with pytest.raises(um.UniverseError, match=r"no holdout\.start"):
        um.holdout_start(keyless)
    junk = tmp_path / "junk.yaml"
    junk.write_text("holdout:\n  start: soon\n", encoding="utf-8")
    with pytest.raises(um.UniverseError, match="not a date"):
        um.holdout_start(junk)


def test_an_unquoted_date_in_the_gate_file_is_read_the_same_way(tmp_path: Path) -> None:
    """PyYAML gives a `date` for an unquoted value and a `str` for a quoted one."""
    unquoted = tmp_path / "a.yaml"
    unquoted.write_text("holdout:\n  start: 2025-01-01\n", encoding="utf-8")
    quoted = tmp_path / "b.yaml"
    quoted.write_text('holdout:\n  start: "2025-01-01"\n', encoding="utf-8")
    assert um.holdout_start(unquoted) == um.holdout_start(quoted) == D(2025, 1, 1)
