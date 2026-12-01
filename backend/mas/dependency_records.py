"""Resolve durable instance edges separately from logical downstream handoffs."""


class DependencyIndex:
    def __init__(self, records, graph):
        self.raw, self.latest = {}, {}
        self.membership = {role: loop['id'] for loop in (graph.get('loops') or [])
                           for role in [loop['driver'], *loop['reviewers']]}
        for record in records:
            state = record['data']
            if state.get('member_of'):
                continue
            self.raw[state['stage_id']] = record
            self.latest[state['stage_id']] = record
            if logical := state.get('definition', {}).get('logical_stage_id'):
                self.latest[logical] = record

    def predecessor(self, record, stage_id):
        state = record['data']
        owner = state.get('definition', {}).get('logical_stage_id') or state['stage_id']
        own_loop = self.membership.get(owner)
        # A bare initial role is also an immutable round-1 instance ID. Inside
        # that same loop it must not drift to a later instance of the role.
        if own_loop and self.membership.get(stage_id) == own_loop:
            return self.raw.get(stage_id)
        return self.latest.get(stage_id)
