"""Revalidate read ranges without carrying source bodies into a fresh session."""

from .config import DomainError
from .security import digest


def index(resources, records, node_id, candidate_version, limit=12):
    result, seen = [], set()
    for previous in reversed(records):
        if previous['id'] == node_id:
            continue
        for item in reversed(previous['data'].get('context_documents', [])):
            ref = item.get('ref', '')
            # Mutable working copies are compared against the frozen candidate.
            current_ref = 'candidate-file:' + ref[5:] if ref.startswith('file:') else ref
            if current_ref not in resources.items:
                diff_ref = 'candidate-diff:' + current_ref.removeprefix('candidate-file:')
                if current_ref.startswith('candidate-file:') and diff_ref in resources.items:
                    key = (current_ref, 'removed')
                    if key not in seen:
                        seen.add(key)
                        result.append({'ref': None, 'previous_ref': ref, 'state': 'removed', 'diff_ref': diff_ref,
                                       'previous_node': previous['id'], 'current_candidate_version': candidate_version})
                        if len(result) >= limit:
                            return result
                continue
            candidate = current_ref.startswith('candidate-file:')
            immutable = ref.startswith(('doc:', 'doc-page:', 'source-file:'))
            lines = item.get('lines')
            if (not item.get('sha256') and isinstance(lines, list) and len(lines) == 2
                    and all(type(line) is int for line in lines) and 1 <= lines[0] <= lines[1]
                    and (immutable or (candidate and item.get('candidate_version') == candidate_version))):
                key = (current_ref, 'lines', *lines)
                if key not in seen:
                    seen.add(key)
                    result.append({'ref': current_ref, 'lines': lines, 'state': 'legacy_location_only',
                                   'previous_node': previous['id'], 'read_candidate_version': item.get('candidate_version')})
                    if len(result) >= limit:
                        return result
                continue
            offset, count = item.get('offset', 0), item.get('characters', 0)
            if type(offset) is not int or type(count) is not int or offset < 0 or count <= 0:
                continue
            key = (current_ref, offset, count)
            if key in seen:
                continue
            if not candidate and not immutable:
                continue
            entry = {'ref': current_ref, 'offset': offset, 'characters': count,
                     'previous_node': previous['id'], 'read_candidate_version': item.get('candidate_version')}
            if item.get('sha256'):
                try:
                    fragment = resources.items[current_ref][1]()[offset:offset+count]
                except (DomainError, OSError):
                    continue
                checksum = digest(fragment)
                entry.update(sha256=checksum, previous_sha256=item['sha256'],
                             state='unchanged' if len(fragment) == count and checksum == item['sha256'] else 'changed')
                if candidate:
                    entry['current_candidate_version'] = candidate_version
                    name = current_ref.removeprefix('candidate-file:')
                    if 'candidate-diff:' + name in resources.items:
                        entry['diff_ref'] = 'candidate-diff:' + name
            elif immutable or (candidate and item.get('candidate_version') == candidate_version):
                # Old records carry locations, never a fabricated content identity.
                entry['state'] = 'legacy_location_only'
            else:
                continue
            seen.add(key)
            result.append(entry)
            if len(result) >= limit:
                return result
    return result
