import pytest

from omphjc.tools.pythia.shower_statistics import ShowerStatistics


def test_the_statistics_are_read_from_pythias_banner_and_table() -> None:
    log = (
        " |  |    This is PYTHIA version 8.318      |  | \n"
        " | Les Houches User Process(es)                  9999 |"
        "        1000       1000        800 |   1.000e-09  0.000e+00 |\n"
        " | sum                                                |"
        "        1000       1000        800 |   1.000e-09  0.000e+00 |\n"
    )
    statistics = ShowerStatistics.from_log(log)
    assert statistics.pythia_version == "8.318"
    assert (statistics.events_read, statistics.events_selected) == (1000, 1000)
    assert statistics.events_accepted == 800
    with pytest.raises(ValueError, match="banner"):
        ShowerStatistics.from_log("no banner")
    with pytest.raises(ValueError, match="statistics"):
        ShowerStatistics.from_log("This is PYTHIA version 8.318 and nothing else")
