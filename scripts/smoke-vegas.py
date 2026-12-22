"""Probe a live connector; optionally exercise an empty project with generated media."""

import argparse
import json
import math
from pathlib import Path
import struct
import sys
import time
import uuid
import wave

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cutbridge.bridge import Bridge, user_folder
from cutbridge.schemas import ToolError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', help='Mailbox matching the VEGAS connector')
    parser.add_argument('--edit-empty-project', action='store_true',
                        help='Add generated audio and edit it (needs an empty, unsaved project)')
    parser.add_argument('--save', action='store_true',
                        help='Also save the project and render into CutBridge/checks in your profile. VEGAS may then reopen the saved test project at startup')
    arguments = parser.parse_args()
    bridge = Bridge(arguments.home)

    def execute(tool, params, timeout=60, approval_timeout=1860):
        receipt = bridge.call(tool, params)
        deadline = time.monotonic() + timeout
        approval_deadline = None
        announced_approval = False
        awaiting = False
        result = {}
        while time.monotonic() < (approval_deadline if awaiting else deadline):
            result = bridge.job_status(receipt['job_id'])
            if result['state'] == 'completed':
                return result['result']
            if result['state'] == 'failed':
                raise ToolError(f"{tool}: {result.get('error')}")
            if result.get('connector_state') == 'interrupted':
                raise ToolError(f"{tool}: connector interrupted ({result.get('detail') or 'stopped'}); "
                                f"job_id {receipt['job_id']} has unknown effects, never replay it automatically")
            payload = result.get('result')
            held = result['state'] == 'running' and isinstance(payload, dict) and payload.get('awaiting_approval') is True
            if held:
                if not announced_approval:
                    card = payload.get('render') if isinstance(payload.get('render'), dict) else {}
                    target = card.get('file_name') or params.get('path') or tool
                    tpl = f" ({card['template']})" if card.get('template') else ''
                    print(f"WAITING FOR APPROVAL: {target}{tpl} - click Export in the CutBridge panel (job {receipt['job_id']}).", flush=True)
                    announced_approval = True
                if not awaiting:
                    awaiting = True
                    approval_deadline = time.monotonic() + approval_timeout
            elif awaiting:
                awaiting = False
                deadline = time.monotonic() + timeout
                print(f"Approved; waiting for {tool} to finish...", flush=True)
            time.sleep(0.2)
        if awaiting:
            raise ToolError(f"{tool}: still awaiting approval in the CutBridge panel after {approval_timeout} seconds "
                            f"(job_id {receipt['job_id']}); click Export or Refuse, never replay it automatically")
        raise ToolError(f"{tool}: still unresolved after {timeout} seconds (last job state: {result.get('state')}, "
                        f"job_id {receipt['job_id']}); it may still run, so never replay it automatically")

    status = bridge.status()
    print('status: ' + json.dumps(status, ensure_ascii=False, indent=2), flush=True)
    if not status['online']:
        raise ToolError(f"Connector not online (state: {status['state']}, home: {status['home']}). "
                        'Open VEGAS and Tools > Extensions > CutBridge; the window footer must show the same home.')
    if arguments.edit_empty_project and arguments.save and status.get('export_mode') == 'approval':
        print('NOTE: export_mode is approval; the render will wait for Export in the CutBridge panel.', flush=True)
    project = execute('vegas_get_project', {})
    report = {'connection': 'passed', 'project': project}
    if not arguments.edit_empty_project:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if project.get('tracks') or project.get('path') or project.get('truncated'):
        raise ToolError('The smoke edit requires an empty, unsaved project. Existing work was not changed.')
    scratch = user_folder() / 'checks' / ('smoke-' + uuid.uuid4().hex)
    scratch.mkdir(parents=True)
    source = scratch / 'source.wav'
    with wave.open(str(source), 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(44100)
        samples = bytearray()
        for index in range(88200):
            samples.extend(struct.pack('<h', int(3000 * math.sin(index * 2 * math.pi * 440 / 44100))))
        output.writeframes(samples)
    guard = {'project_token': project['project_token']}  # stable for this project; refuses edits if another one is opened
    probe = execute('vegas_probe_media', {'paths': [str(source)]})
    if not probe['media'][0]['has_audio']:
        raise ToolError('VEGAS did not recognize generated audio')
    settings = execute('vegas_set_project', {**guard, 'width': 1920, 'height': 1080, 'fps': 30})
    execute('vegas_add_clips', {**guard, 'clips': [{'path': str(source), 'start': 0, 'duration': 1.5,
             'offset': 0.25, 'fade_in': 0.1, 'fade_out': 0.1, 'name': 'CutBridge smoke'}]})
    timeline = execute('vegas_get_project', {})
    tracks = timeline['tracks']
    if len(tracks) != 1 or len(tracks[0]['events']) != 1:
        raise ToolError('Unexpected timeline after generated audio insertion')
    event = tracks[0]['events'][0]
    if abs(event['duration'] - 1.5) > 0.01 or abs(event['offset'] - 0.25) > 0.01:
        raise ToolError('Timeline/source timing readback mismatch')
    target = {**guard, 'event_id': event['event_id']}
    execute('vegas_edit_event', {**target, 'mute': True})
    muted = execute('vegas_get_project', {})['tracks'][0]['events'][0]['mute']
    if muted is not True:
        raise ToolError('Event mute readback failed')
    execute('vegas_edit_event', {**target, 'mute': False})
    split_receipt = execute('vegas_split_event', {**target, 'position': 0.75})
    split = execute('vegas_get_project', {})['tracks'][0]['events']
    if len(split) != 2 or any(abs(item['duration'] - 0.75) > 0.01 for item in split):
        raise ToolError('Split readback failed')
    report.update({'edit_split': 'passed', 'video_settings': settings, 'artifacts': str(scratch)})

    def finish(steps):
        report.update(steps)
        (scratch / 'verification.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))

    def delete_right_part():
        execute('vegas_delete_event', {**guard, 'event_id': split_receipt['right_event_id']})
        remaining = execute('vegas_get_project', {})['tracks'][0]['events']
        if len(remaining) != 1:
            raise ToolError('Event deletion readback failed')

    if not arguments.save:
        delete_right_part()
        finish({'delete': 'passed', 'save': 'not exercised (pass --save)', 'render': 'not exercised (needs --save)'})
        return
    save_path = scratch / 'smoke.veg'
    execute('vegas_save_project', {**guard, 'path': str(save_path)})
    if not save_path.is_file() or save_path.stat().st_size == 0:
        raise ToolError('Project save did not produce a file')
    renderers = execute('vegas_list_renderers', {})['renderers']
    candidates = [renderer for renderer in renderers if '.wav' in str(renderer['extensions']).lower()]
    if not candidates:
        raise ToolError('No installed WAV renderer; project saved but rendering remains unverified')
    renderer = candidates[0]
    templates = renderer['templates']
    template = next((name for name in templates if '16' in name and 'PCM' in name.upper()), templates[0])
    render_path = scratch / 'render.wav'
    rendered = execute('vegas_render', {**guard, 'path': str(render_path), 'renderer': renderer['name'],
                                      'template': template, 'start': 0, 'duration': 1.5})
    if not render_path.is_file() or render_path.stat().st_size < 44:
        raise ToolError('Render did not produce an audio file')
    delete_right_part()
    finish({'save': 'passed', 'render': rendered, 'delete': 'passed',
            'note': f'the project now points to {save_path}'})


if __name__ == '__main__':
    try:
        main()
    except (ToolError, OSError, KeyError, ValueError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
