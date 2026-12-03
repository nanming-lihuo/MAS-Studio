from io import BytesIO

import pytest
from PIL import Image

from mas.config import DomainError
from mas.delivery import file_evidence


def test_png_delivery_requires_complete_decodable_image(tmp_path):
    target = tmp_path / 'chart.png'
    target.write_bytes(b'\x89PNG\r\n\x1a\n' + b'not an image')
    with pytest.raises(DomainError, match='完整解码'):
        file_evidence(tmp_path, 'chart.png')
    buffer = BytesIO()
    Image.new('RGB', (320, 200), 'blue').save(buffer, format='PNG')
    target.write_bytes(buffer.getvalue())
    info, content = file_evidence(tmp_path, 'chart.png')
    assert info['validation'] == {'format': 'PNG', 'width': 320, 'height': 200, 'decoded': True}
    assert info['download'] and content == buffer.getvalue()
    target.write_bytes(buffer.getvalue()[:-20])
    with pytest.raises(DomainError, match='完整解码'):
        file_evidence(tmp_path, 'chart.png')
