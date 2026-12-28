"""Audited manifest migration for the Windows lexical-path-only input fix.

Default is read-only. Does not run searches/simulations or unpickle caches.
Apply only after stopping the batch process and updating the frozen worktree.
"""
import argparse
import hashlib
import json
from pathlib import Path

from experiments.real_heterogeneous.inputs import Chapter4Input
from experiments.real_heterogeneous.eo_priority.runner import code_digest, matrix
from experiments.real_heterogeneous.pilot_scenarios import read

KEY = 'experiments/real_heterogeneous/inputs.py'
OLD = {'061af2eac47c5e1652ef98774cdfd74f25a64be1bd6253f31c6a1693e631efb4',
       '3c2ab91074caa4b64b7b4109af82573f3dc2391d57e1acc43efa8316957cfaf0'}
FIXED = {'f0ef265ede0da3be80322bd8d81c57633fa0966330a95b06137b0f3c708fd0bf',
         '6c4c140b7eb036cc7856c957a017a17c9cca6b1b9a9ffb70cf84c2d84003b41d'}
ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked_replacement(previous, expected):
    """Only one pre-audited source file may differ, including LF/CRLF variants."""
    old_code = previous['code_sha256']; new_code = expected['code_sha256']
    if {k:v for k,v in previous.items() if k!='code_sha256'} != {
            k:v for k,v in expected.items() if k!='code_sha256'}:
        raise ValueError('Resume configuration/input/protocol changed; refusing migration')
    if previous == expected:
        return None
    changed = {k for k in old_code.keys() | new_code.keys() if old_code.get(k)!=new_code.get(k)}
    if changed != {KEY} or old_code.get(KEY) not in OLD or new_code.get(KEY) not in FIXED:
        raise ValueError(f'Unaudited code changes: {sorted(changed)}; use the clean fixed worktree')
    return {**previous, 'code_sha256': new_code}


def plan(output):
    output = Path(output).resolve()
    config = read(output/'config.json')
    frozen = read(ROOT/'experiments/real_heterogeneous/eo_priority/configs/natural_eo15_formal.json')
    if config != frozen:
        raise ValueError('Batch config differs from frozen natural_eo15_formal.json')
    current = code_digest()
    if current.get(KEY) not in FIXED:
        raise ValueError('This worktree does not contain the audited input path fix')
    rows = []
    for priority, deadline, coverage, method, seed in matrix(config):
        folder = output/f'{priority}_d{deadline}_{"cover" if coverage else "free"}_{method}_s{seed}'
        path = folder/'manifest.json'
        if not path.exists(): continue
        previous = read(path)
        model = Chapter4Input(output/f'{priority}_d{deadline}.json')
        expected = dict(input_sha256=model.input_sha256, method=method, coverage_constraint=coverage,
            search_seed=seed, unique_budget=config['unique_budget'], population=config['population'],
            iterations=config['iterations'], phase_iterations=config['phase_iterations'],
            elitism_ratio=config['elitism_ratio'], operators=config['operators'],
            operator_selection=config['operator_selection'], exact_budget=config['exact_boundaries'],
            initial_policy=config['initial_policy'], runtime_ticks=config['runtime_ticks'],
            runtime_wall_seconds=config['runtime_wall_seconds'], soft_periods_ms=config['soft_periods_ms'],
            code_sha256=current)
        replacement = checked_replacement(previous, expected)
        # Protect all completed evaluation data. No pickle loading is required.
        protected = {str(p.relative_to(output)): digest(p) for p in folder.rglob('*')
                     if p.is_file() and p.name!='manifest.json' and 'path_normalization_recovery' not in p.parts}
        rows.append(dict(folder=folder, manifest=path, before_sha=digest(path),
                         replacement=replacement, protected=protected,
                         status=read(folder/'summary.json').get('status') if (folder/'summary.json').exists() else 'INTERRUPTED'))
    return output, rows


def repair(output, *, apply=False):
    output, rows = plan(output)  # Validate EVERY existing run before any mutation.
    report = []
    for row in rows:
        replacement = row['replacement']; folder = row['folder']; path = row['manifest']
        report.append(dict(run=folder.name, status=row['status'],
                           manifest_action='MIGRATE' if replacement else 'ALREADY_COMPATIBLE'))
        if not apply or replacement is None: continue
        if digest(path)!=row['before_sha'] or any(digest(output/p)!=h for p,h in row['protected'].items()):
            raise RuntimeError('Run files changed during audit; stop the batch before repair')
        backup = folder/'path_normalization_recovery'
        backup.mkdir(exist_ok=True)
        for name in ('manifest.json','summary.json','exception.log'):
            source = folder/name; target = backup/(name+'.before')
            if source.exists():
                if target.exists() and target.read_bytes()!=source.read_bytes():
                    raise ValueError(f'Existing recovery backup differs: {target}')
                if not target.exists(): target.write_bytes(source.read_bytes())
        target = path.with_suffix('.pathfix.tmp')
        target.write_text(json.dumps(replacement,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        target.replace(path)
        assert all(digest(output/p)==h for p,h in row['protected'].items())
        (backup/'audit.json').write_text(json.dumps({
            'kind':'PATH_IO_ONLY_NO_ALGORITHM_OR_INPUT_CHANGE',
            'manifest_before_sha256':row['before_sha'], 'manifest_after_sha256':digest(path),
            'preserved_files_sha256':row['protected'], 'prior_status':row['status'],
        },ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--apply',action='store_true',help='Back up and migrate only audited code hashes')
    a = p.parse_args()
    for row in repair(a.output,apply=a.apply):
        print(f'{row["run"]} | {row["status"]} | {row["manifest_action"]}',flush=True)
    print('APPLIED; caches/checkpoints/results preserved' if a.apply else 'DRY RUN; no files changed',flush=True)


if __name__=='__main__': main()
