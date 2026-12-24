import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from logclust.analyzer import analyze_file  # noqa: E402
from logclust.evaluation import load_incidents, load_labels  # noqa: E402
from logclust.generator import write_dataset  # noqa: E402


@pytest.fixture(scope="session")
def dataset(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    info = write_dataset(str(d), seed=7)
    return {"dir": str(d), "info": info, "log": os.path.join(d, "app.log"),
            "labels": load_labels(os.path.join(d, "labels.csv")),
            "incidents": load_incidents(os.path.join(d, "incidents.json"))}


@pytest.fixture(scope="session")
def result(dataset):
    return analyze_file(dataset["log"])
