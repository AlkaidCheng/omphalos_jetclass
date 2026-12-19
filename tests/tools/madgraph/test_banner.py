import gzip
import re
import zlib
from pathlib import Path

import pytest

from omphjc.exceptions import InvalidFileError
from omphjc.tools.madgraph.banner import Banner
from omphjc.tools.madgraph.madspin_card import MadSpinCard
from omphjc.tools.madgraph.proc_card import ProcCard
from omphjc.tools.madgraph.slha_card import SLHACard

BANNER = Path(__file__).parents[2] / "data" / "madgraph" / "TTBar_banner.txt"


def test_banner_of_a_decayed_sample() -> None:
    banner = Banner.read(BANNER)
    assert banner.version == "3.5.7"
    assert banner.n_events == 10000
    assert banner.cross_section_pb == pytest.approx(1.052824254921272)
    assert banner.cross_section_error_pb == pytest.approx(2.398374998897e-3)
    assert banner.seed == 42
    assert banner.run_card.settings["ebeam1"] == 6500.0
    assert banner.run_card.settings["pt_min_pdg"] == {6: 450.0}
    assert banner.uses_madspin is True


def test_banner_file_without_init_block_has_no_error() -> None:
    text = BANNER.read_text()
    text = re.sub(r"<madspin>.*?</madspin>\n", "", text, flags=re.S)
    text = re.sub(r"<init>.*?</init>\n", "", text, flags=re.S)
    banner = Banner.from_text(text)
    assert banner.cross_section_pb == pytest.approx(1.052824254921272)
    assert banner.cross_section_error_pb is None
    assert banner.uses_madspin is False


def test_the_cards_of_the_header_are_held_as_objects() -> None:
    banner = Banner.read(BANNER)
    assert (banner.proc_card, banner.param_card) == (None, None)
    assert banner.madspin_card == MadSpinCard(
        options={"max_weight_ps_point": 400},
        decays=frozenset(
            {
                "t > w+ b, w+ > j j",
                "t~ > w- b~, w- > j j",
                "w+ > j j",
                "w- > j j",
            }
        ),
    )
    text = BANNER.read_text().replace(
        "<MGRunCard>",
        "<MG5ProcCard>\n<![CDATA[\ngenerate p p > t t~ @0\n]]>\n</MG5ProcCard>\n"
        "<slha>\nBLOCK MASS\n    6 1.725e+02\n</slha>\n<MGRunCard>",
    )
    banner = Banner.from_text(text)
    assert banner.proc_card == ProcCard(commands=("generate p p > t t~ @0",))
    assert banner.param_card == SLHACard.from_text("BLOCK MASS\n    6 1.725e+02")
    assert banner.param_card.entries == (("block", "mass"), ("block", "mass", 6, 172.5))


def test_gzipped_event_file_is_read_up_to_the_first_event(tmp_path: Path) -> None:
    events = "<event>\n" + "0 0 0 0 0 0\n" * 1000 + "</event>\n"
    path = tmp_path / "unweighted_events.lhe.gz"
    with gzip.open(path, "wt") as stream:
        stream.write(BANNER.read_text() + events * 50)
    banner = Banner.read(path)
    assert banner.n_events == 10000
    assert banner.cross_section_error_pb == pytest.approx(2.398374998897e-3)


def test_a_file_whose_banner_is_not_valid_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "run_01_tag_1_banner.txt"
    path.write_text(
        re.sub(r"<MGVersion>.*?</MGVersion>\n", "", BANNER.read_text(), flags=re.S)
    )
    message = f"{path} holds no valid MadGraph banner: the MGVersion block is missing"
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        Banner.read(path)


def test_a_gzip_file_cut_short_after_its_header_gives_its_banner(
    tmp_path: Path,
) -> None:
    compressor = zlib.compressobj(wbits=31)  # 31: a gzip header and trailer
    header = compressor.compress(BANNER.read_bytes())
    header += compressor.flush(zlib.Z_SYNC_FLUSH)
    events = compressor.compress(b"<event>\n0 0 0 0 0 0\n</event>\n" * 1000)
    path = tmp_path / "unweighted_events.lhe.gz"
    path.write_bytes(header + (events + compressor.flush())[:8])
    assert Banner.read(path).n_events == 10000


def test_a_gzip_file_cut_short_in_its_header_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "unweighted_events.lhe.gz"
    complete = gzip.compress(BANNER.read_bytes(), mtime=0)
    path.write_bytes(complete[: len(complete) // 2])
    message = (
        f"{path} is not a valid gzip file: Compressed file ended before the "
        "end-of-stream marker was reached"
    )
    with pytest.raises(InvalidFileError, match=f"^{re.escape(message)}$"):
        Banner.read(path)


def test_a_card_in_the_banner_that_is_not_valid_is_named() -> None:
    text = BANNER.read_text().replace(
        "</MGRunCard>", "{25: } = pt_min_pdg ! min pt for a pdg\n</MGRunCard>", 1
    )
    message = "invalid run card: Malformed PDG mapping: '{25: }'"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        Banner.from_text(text)


def test_text_without_a_banner_is_rejected() -> None:
    with pytest.raises(ValueError, match="MGGenerationInfo"):
        Banner.from_text("<LesHouchesEvents>\n<header>\n</header>\n")
    with pytest.raises(ValueError, match="MGVersion"):
        Banner.from_text(
            "<MGGenerationInfo>\n#  Number of Events : 1\n"
            "#  Integrated weight (pb) : 2.0\n</MGGenerationInfo>\n"
        )


@pytest.mark.parametrize("error_pb", [1e200, 1e-200])
def test_an_error_whose_square_a_float_cannot_hold_is_kept(error_pb: float) -> None:
    text = BANNER.read_text().replace("2.398374998897E-03", f"{error_pb:E}", 1)
    assert Banner.from_text(text).cross_section_error_pb == error_pb


def test_malformed_init_block_is_rejected() -> None:
    header = BANNER.read_text()
    header = re.sub(r"<init>.*?</init>\n", "", header, flags=re.S)
    beams = "2212 2212 6.5e3 6.5e3 0 0 247000 247000 -4 2\n"
    one_subprocess = " 1.05e+00 2.40e-03 1.05e+00 1\n"
    with pytest.raises(ValueError, match="announces 2 subprocess lines but holds 1"):
        Banner.from_text(header + "<init>\n" + beams + one_subprocess + "</init>\n")
    with pytest.raises(ValueError, match="beam line"):
        Banner.from_text(header + "<init>\n2212 2212\n</init>\n")
    with pytest.raises(ValueError, match="incomplete"):
        Banner.from_text(
            header + "<init>\n" + beams.replace(" 2\n", " 1\n") + " 1.05\n</init>\n"
        )


def test_banner_reads_fortran_errors_and_rejects_infinite_ones() -> None:
    text = BANNER.read_text()
    fortran = text.replace("2.398374998897E-03", "2.398374998897D-03", 1)
    assert fortran != text
    assert Banner.from_text(fortran).cross_section_error_pb == pytest.approx(
        2.398374998897e-3
    )
    with pytest.raises(ValueError, match="subprocess error"):
        Banner.from_text(text.replace("2.398374998897E-03", "inf", 1))
