"""Postprocess bounded pilot results and run three declared activity scenarios."""
import argparse
import csv
from fractions import Fraction
from pathlib import Path

from .pilot_scenarios import ROOT, read, save, write_config, evaluate, reference_mapping
from .pilot_delivery import build_config
from .pilot_validation import finalize_interface
from .inputs import Chapter4Input
from .algorithm import exact_check, physical_cycle_result


def sensitivity(config, mapping, output):
    model = Chapter4Input(config)
    rows = []
    for fraction in (Fraction(1, 4), Fraction(1, 2), Fraction(1)):
        c = build_config(ROOT/'contracts', model.config['scenario'], read(ROOT/'power_assumptions.json'),
                         tick_ns=model.config['tick_ns'], active_fraction=fraction)
        path = output/f'activity_{fraction.numerator}_{fraction.denominator}.json'
        write_config(path, c)
        variant = Chapter4Input(path)
        record = evaluate(variant, mapping, 'same_mapping_activity_sensitivity')
        if record.bounds is None:
            raise RuntimeError('Same fixed-occupancy mapping lost applicability')
        _, result = exact_check(record, variant.platform, record.energy_power, 1000)
        rows.append({'activity_fraction': str(fraction), 'scope': 'ASSUMPTION_NOT_MEASURED_INTERVAL',
            'bounds_mw': [record.bounds.intersection.lower_mw, record.bounds.intersection.upper_mw],
            'cycle': physical_cycle_result(result, variant.config['tick_ns'])})
    save(output/'sensitivity.json', rows)
    return rows


def export_case(source, config, target):
    model = Chapter4Input(config)
    summary = read(source/'summary.json')
    mapping = {tuple(map(int, key.split(':'))): rid for key, rid in summary['winner']['mapping'].items()}
    record = evaluate(model, mapping, summary['winner']['candidate'])
    interface = read(source/'runtime_interface.json')
    finalize_interface(interface, record, model)
    target.mkdir(parents=True, exist_ok=False)
    for name in ('summary.json', 'runtime_trace.json', 'mixed_runtime.json'):
        if (source/name).exists(): save(target/name, read(source/name))
    save(target/'runtime_interface.json', interface)
    save(target/'provenance.json', {'original_output': str(source), 'config': str(config),
                                  'input_sha256': model.input_sha256, 'status': 'BOUNDED_MODEL_VALIDATION'})
    return mapping


def export_scan(source, target):
    rows = read(source/'scene_results.json')
    save(target/'reference_scan.json', rows)
    fields = ['scene', 'candidate', 'rta_feasible', 'lower_mw', 'upper_mw', 'seconds', 'hyperperiod_ticks']
    with (target/'reference_scan.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fields); writer.writeheader()
        for row in rows:
            writer.writerow({**{k: row[k] for k in fields if k not in ('lower_mw', 'upper_mw')},
                             **{k: None if row['energy'] is None else row['energy'][k]
                                for k in ('lower_mw', 'upper_mw')}})


def parameter_table(output):
    fields = ['parameter_key', 'resource', 'node_aliases', 'mean_ns', 'conservative_ns', 'proven_WCET']
    with Path(output).open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fields); writer.writeheader()
        for p in read(ROOT/'contracts/optimizer_parameters.json')['parameter_classes']:
            writer.writerow({'parameter_key': p['parameter_key'], 'resource': p['resource'],
                'node_aliases': '|'.join(p['node_aliases']), 'mean_ns': p['statistics']['mean_ns'],
                'conservative_ns': p['proposed_scheduling_demand_ns'], 'proven_WCET': False})


def capacity_probe(config, output):
    """Single-application service capacity, with an explicitly loose probe deadline."""
    from .algorithm import evaluate_activity_mapping
    model = Chapter4Input(config)
    if output.exists(): raise FileExistsError(output)
    output.mkdir(parents=True)
    rows = []
    from copy import deepcopy
    for mode in ('cpu_first', 'time_first', 'energy_proxy', 'fpga_first'):
        mapping = reference_mapping(model, mode)
        for original in model.hard_tasks:
            task = deepcopy(original)
            # Deliberately a capacity probe, NOT an application release requirement.
            task.period = task.deadline = 2*sum(max(p.execution_time+p.reconfiguration_time
                for p in model.capabilities[(task.task_id, nid)].resource_parameters.values()) for nid in task.nodes)
            task.phase = 0
            caps = {k: v for k, v in model.capabilities.items() if k[0] == task.task_id}
            selected = {k: v for k, v in mapping.items() if k[0] == task.task_id}
            record = evaluate_activity_mapping(mode, selected, [task], model.platform, caps,
                model.search_power(), activity_builder=model.power_and_activities)
            row = {'mode': mode, 'task': model.task_names[task.task_id],
                   'rta_feasible': record.rta_schedulable, 'probe_period_ticks': task.period,
                   'tick_ns': model.config['tick_ns'], 'scope': 'SINGLE_APPLICATION_CAPACITY_NOT_FINAL_PERIOD'}
            if record.bounds:
                evaluator, result = exact_check(record, model.platform, record.energy_power, 1000)
                job = min(evaluator.schedule.jobs.values(), key=lambda j: j.job.release_time)
                ends = []
                for node in job.node_schedules.values():
                    ends.extend(i.end for i in node.cpu_intervals)
                    if node.fpga_interval: ends.append(node.fpga_interval.execution_end)
                    if node.npu_interval: ends.append(node.npu_interval.end)
                row.update(single_job_finish_ticks=max(ends)-job.job.release_time,
                    response_ticks=record.rta_result.task_results[task.task_id].worst_response_time,
                    lower_mw=record.bounds.intersection.lower_mw, upper_mw=record.bounds.intersection.upper_mw,
                    cycle=physical_cycle_result(result, model.config['tick_ns']))
            rows.append(row); save(output/'capacity.json', rows)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sensitivity', action='store_true')
    parser.add_argument('--capacity', action='store_true')
    args = parser.parse_args()
    if args.capacity:
        capacity_probe(args.config, args.output)
        return
    if args.source is None: parser.error('--source required unless --capacity')
    mapping = export_case(args.source, args.config, args.output)
    if args.sensitivity: sensitivity(args.config, mapping, args.output/'activity')


if __name__ == '__main__': main()
