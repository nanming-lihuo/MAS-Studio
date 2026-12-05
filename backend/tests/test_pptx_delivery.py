from hashlib import sha256
from io import BytesIO
import zipfile

import pytest
from pptx import Presentation

from mas.config import DomainError
from mas.delivery import OUTPUT_LIMIT, file_evidence, validate_delivery
from mas.run_config import OutputCheck


def deck(slides=1):
    presentation = Presentation()
    for _ in range(slides):
        presentation.slides.add_slide(presentation.slide_layouts[6])
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def rewrite(blob, changes=(), extra=()):
    output = BytesIO()
    with zipfile.ZipFile(BytesIO(blob)) as source, zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as dest:
        changes = dict(changes)
        for item in source.infolist():
            if item.filename not in changes or changes[item.filename] is not None:
                dest.writestr(item.filename, changes.get(item.filename, source.read(item)))
        for name, content in extra:
            dest.writestr(name, content)
    return output.getvalue()


def test_real_pptx_evidence_and_config(tmp_path):
    validate_delivery(tmp_path, 'run.py', ['slides.pptx'], 'python')
    original = deck(2)
    (tmp_path / 'slides.pptx').write_bytes(original)
    info, content = file_evidence(tmp_path, 'slides.pptx')
    assert content == original
    assert info['bytes'] == len(original) and info['sha256'] == sha256(original).hexdigest()
    assert info['download']
    assert info['validation'] == {'format': 'PPTX', 'package_checked': True, 'parsed': True, 'slides': 2}
    with pytest.raises(DomainError, match='精确文本'):
        file_evidence(tmp_path, 'slides.pptx', OutputCheck(exact_text='hello'))
    with pytest.raises(DomainError, match='适用于 CSV'):
        file_evidence(tmp_path, 'slides.pptx', OutputCheck(min_rows=1))


@pytest.mark.parametrize('bad', [b'not a zip', b'PK\x03\x04broken', deck()[:-20]], ids=['signature', 'fake-zip', 'truncated'])
def test_corrupt_or_fake(tmp_path, bad):
    (tmp_path / 'slides.pptx').write_bytes(bad)
    with pytest.raises(DomainError):
        file_evidence(tmp_path, 'slides.pptx')


def test_missing_empty_and_oversize(tmp_path):
    target = tmp_path / 'slides.pptx'
    assert file_evidence(tmp_path, target.name) is None
    target.write_bytes(b'')
    assert file_evidence(tmp_path, target.name) is None
    with target.open('wb') as stream:
        stream.truncate(OUTPUT_LIMIT + 1)
    assert file_evidence(tmp_path, target.name) is None


@pytest.mark.parametrize('bad', [
    deck(0),
    rewrite(deck(), [('[Content_Types].xml', None)]),
    rewrite(deck(), [('ppt/presentation.xml', b'<broken')]),
    rewrite(deck(), extra=[('../escape.xml', b'<x/>')]),
    rewrite(deck(), extra=[('evil/vbaProject.bin', b'bad')]),
    rewrite(deck(), extra=[('bad.xml', b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')]),
    rewrite(deck(), extra=[('bad.rels', b'<Relationships><Relationship TargetMode="External" Target="https://example.invalid"/></Relationships>')]),
    rewrite(deck(), extra=[('unreferenced.xml', b'<broken')]),
], ids=['zero-slides', 'missing-types', 'bad-presentation', 'traversal', 'vba', 'dtd', 'external', 'bad-xml'])
def test_unsafe_or_invalid_packages(tmp_path, bad):
    (tmp_path / 'slides.pptx').write_bytes(bad)
    with pytest.raises(DomainError, match='PPTX'):
        file_evidence(tmp_path, 'slides.pptx')


def test_relationship_target_is_case_sensitive(tmp_path):
    blob = deck()
    with zipfile.ZipFile(BytesIO(blob)) as package:
        relationships = package.read('_rels/.rels')
    relationships = relationships.replace(
        b'</Relationships>',
        b'<Relationship Id="case-test" Type="urn:test" Target="ppt/slides/SLIDE1.xml"/></Relationships>',
    )
    (tmp_path / 'slides.pptx').write_bytes(rewrite(blob, [('_rels/.rels', relationships)]))
    with pytest.raises(DomainError, match='PPTX'):
        file_evidence(tmp_path, 'slides.pptx')


def test_archive_bounds(tmp_path):
    target = tmp_path / 'slides.pptx'
    target.write_bytes(rewrite(deck(), extra=[(f'extra/{i}.txt', b'x') for i in range(3001)]))
    with pytest.raises(DomainError, match='PPTX'):
        file_evidence(tmp_path, target.name)
    target.write_bytes(rewrite(deck(), extra=[('extra/large.txt', b'x' * 50_000_001)]))
    with pytest.raises(DomainError, match='PPTX'):
        file_evidence(tmp_path, target.name)


def test_slide_limit(tmp_path):
    (tmp_path / 'slides.pptx').write_bytes(deck(501))
    with pytest.raises(DomainError, match='PPTX'):
        file_evidence(tmp_path, 'slides.pptx')
