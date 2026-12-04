import pytest

from mas.delivery import file_evidence
from mas.run_config import OutputCheck
from mas.config import DomainError


def test_exact_text_checks_raw_utf8_bytes_including_newlines(tmp_path):
    output = tmp_path / 'hello.txt'
    rule = OutputCheck(exact_text='Hello, World!\n')
    output.write_bytes(b'Hello, World!\r\n')
    with pytest.raises(DomainError, match='原始字节'):
        file_evidence(tmp_path, 'hello.txt', rule)

    output.write_bytes(b'Hello, World!\n')
    info, content = file_evidence(tmp_path, 'hello.txt', rule)
    assert content == b'Hello, World!\n'
    assert info['validation'] == {'exact_text': True}
