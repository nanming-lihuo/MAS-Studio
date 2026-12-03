import pytest

from mas.config import DomainError
from mas.run_config import validate_config


def test_package_name_cannot_masquerade_as_delivery_dependency_file(tmp_path):
    project = {
        "delivery_entry": "run.py",
        "delivery_outputs": ["results/report.docx"],
        "execution_config": {"dependencies": ["python-docx"]},
    }
    with pytest.raises(DomainError, match="执行依赖文件不能填写 Python 包名"):
        validate_config(tmp_path, project)

    project["execution_config"]["dependencies"] = ["data/observations.csv"]
    assert validate_config(tmp_path, project).dependencies == ["data/observations.csv"]
