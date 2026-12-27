"""BLDC-LSEC v1 acquisition tables. The paired launcher owns the run manifest."""
import csv
import hashlib
import json
import math
import re
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import serial
from mdbu_reference_step import ReferenceSteps, open_mdbu, step_config
from telemetry_capture_schedule import format_utc, utc_now, wait_for_start

PI_FIELDS = ['control_mode','target_rpm','filtered_rpm','speed_error','pi_p','pi_i','pi_duty','pi_sat','speed_valid','speed_age_ms']
HANDOFF_FIELDS = ['startup_handoff_state', 'startup_duty_limit_elapsed_ms', 'startup_handoff_verified_elapsed_ms']
ANN_FIELDS = ['ann_mode','ann_status','ann_trim_rpm','ann_estimate_rpm',
              'ann_feedback_used_rpm','ann_runtime_ms']
MSP_KEYS = ['run_id','sample_index','capture_start_utc','timestamp_us']
MSP_ENGINEERING = ['pwm_duty_cmd_pct','vdc_est_V','encoder_reference_valid','dropped_sample_counter']
F280_FIELDS = ['run_id','sample_index','capture_start_utc','host_elapsed_s','fw_time_s','ms','encoder_rpm',
               'encoder_count_unwrapped','encoder_raw_position','raw']

def writer(stack,path,fields):
    stream=stack.enter_context(path.open('x',newline='',encoding='utf-8'))
    csv_writer=csv.DictWriter(stream,fields)
    csv_writer.writeheader()
    return csv_writer

def start_manifest(args,start_at,run_id):
    if not re.fullmatch(r'[A-Za-z0-9_.-]+',run_id):raise ValueError('Use a filename-safe run ID.')
    pi=args.operating_mode=='bemf_zcd_speed_pi'
    if args.operating_mode not in ('bemf_zcd','bemf_zcd_speed_pi') or args.msp_platform!='MSP430_BEMF_ZCD':
        raise ValueError('IEEE capture needs MSP430_BEMF_ZCD and bemf_zcd or bemf_zcd_speed_pi.')
    if bool(args.gui_duty_command_pct)==pi or bool(args.speed_ref_rpm)!=pi:
        raise ValueError('Supply only the applicable command: GUI duty for duty runs or target RPM for speed PI.')
    value=float(args.speed_ref_rpm if pi else args.gui_duty_command_pct)
    if not math.isfinite(value) or value<0 or (not pi and value>100) or (pi and value==0):
        raise ValueError('Invalid command value.')
    if not all((args.msp_firmware_build,args.f280_firmware_build,args.load_condition,args.nominal_vdc,args.pwm_frequency_hz)):
        raise ValueError('Record both flashed build identifiers, load condition, nominal bus voltage and PWM frequency.')
    if not all(math.isfinite(float(v)) and float(v)>0 for v in (args.nominal_vdc,args.pwm_frequency_hz,args.duration)):
        raise ValueError('Supply finite, positive nominal voltage, PWM frequency and capture duration.')
    startup_config = {
        'acceleration_rate_Hz_per_s': args.acceleration_rate_hz_per_s,
        'acceleration_stop_mHz': args.acceleration_stop_mhz,
        'acceleration_initial_mHz': args.acceleration_initial_mhz,
    }
    if any(value is not None and value < 0 for value in startup_config.values()):
        raise ValueError('Open-loop acceleration settings must be nonnegative.')
    if args.bemf_threshold_counts is not None and not 0 <= args.bemf_threshold_counts <= 65535:
        raise ValueError('BEMF threshold must fit the MSP430 unsigned 16-bit parameter.')
    if args.startup_duty_pct is not None and not 0 <= args.startup_duty_pct <= 100:
        raise ValueError('Startup duty must be between 0 and 100 percent.')
    if args.phase_current_limit_a is not None and (
        not math.isfinite(args.phase_current_limit_a) or args.phase_current_limit_a <= 0
    ):
        raise ValueError('The phase-current limit must be finite and positive.')
    startup_config['startup_duty_pct'] = args.startup_duty_pct
    startup_config['bemf_threshold_counts'] = args.bemf_threshold_counts
    startup_config['phase_current_limit_A'] = args.phase_current_limit_a
    if args.output_dir.exists() and any(args.output_dir.iterdir()):
        raise ValueError('Choose a fresh or empty run directory.')
    args.output_dir.mkdir(parents=True,exist_ok=True)
    mode='speed_rpm' if pi else 'gui_duty_pct'
    record=dict(schema='BLDC-LSEC/1',status='armed',run_id=run_id,session_id=args.session_id or run_id,
        test_id=args.test_id,motor_id=args.motor_id,platform=args.msp_platform,operating_mode=args.operating_mode,
        direction=args.direction,load_condition=args.load_condition,command_kind=mode,command_value=value,
        nominal_vdc_V=float(args.nominal_vdc),pwm_frequency_Hz=float(args.pwm_frequency_hz),
        msp_firmware_build=args.msp_firmware_build,f280_firmware_build=args.f280_firmware_build,
        scheduled_start_utc=format_utc(start_at),duration_s=args.duration,f280_max_age_ms=args.f280_max_age_ms,
        speed_reference_source=args.speed_reference_source,msp_port=args.msp_port,f280_port=args.f280_port,
        msp_baud=args.msp_baud,f280_baud=args.f280_baud,python=sys.version.split()[0],pyserial=serial.__version__)
    if args.vdc_volts_per_count is not None:
        record['vdc_calibration']={'volts_per_count':args.vdc_volts_per_count,'offset_V':args.vdc_offset_v}
    if config := {key: value for key, value in startup_config.items() if value is not None}:
        record['gui_startup_config'] = config
    if args.startup_handoff:
        record['startup_handoff'] = {'shaft_direction_source': 'F280049C_signed_count_travel',
                                     'regulator_feedback_source': 'MSP430_BEMF_period',
                                     'initial_handoff_duty_cap_pct': 16}
    if args.ann_mode:
        record['ann_bench'] = {'mode': 'shadow' if args.ann_mode == 1 else 'active',
                               'controller': 'PI', 'maximum_speed_trim_rpm': 8,
                               'inference_period_ms': 100}
    reference_step = step_config(args)
    if reference_step:
        record['pi_reference_step'] = reference_step
    folder=Path(__file__).parent
    record['recorder_sha256']={name:hashlib.sha256((folder/name).read_bytes()).hexdigest() for name in
        ('ieee_capture.py','telemetry_capture_schedule.py','capture_telemetry_pair_F2800_MSP430.py',
         'capture_motor_data_F280049C_encoder.py','capture_f280049c_shadow_observer.py')}
    if reference_step:
        source = folder/'mdbu_reference_step.py'
        record['recorder_sha256'][source.name] = hashlib.sha256(source.read_bytes()).hexdigest()
    with (args.output_dir/'run.json').open('x',encoding='utf-8') as f:json.dump(record,f,indent=2)
    return record

def finish_manifest(folder,record,status):
    record['status']='recorded' if status==0 else 'incomplete'
    record['exit_code']=status
    tmp=folder/'run.json.part'
    tmp.write_text(json.dumps(record,indent=2),encoding='utf-8')
    tmp.replace(folder/'run.json')

def capture_msp(args,base_fields,derive,gap_counter):
    pi=args.operating_mode=='bemf_zcd_speed_pi'
    if args.ann_mode and (args.startup_handoff or not pi):
        raise ValueError('ANN requires its normal-startup PI bench image.')
    suffix_fields = ANN_FIELDS if args.ann_mode else (HANDOFF_FIELDS if args.startup_handoff else [])
    pi_fields = PI_FIELDS + suffix_fields
    extended_fields = [*base_fields, *pi_fields]
    regular_pi_count = len(base_fields) + len(PI_FIELDS)
    handoff_pi_count = regular_pi_count + len(HANDOFF_FIELDS)
    ann_pi_count = regular_pi_count + len(ANN_FIELDS)
    folder=Path(args.output_dir)
    config = step_config(args)
    if config and args.mdbu_port.upper() == args.port.upper():
        raise ValueError('MDBU control requires a separate port from MSP telemetry.')
    reference_steps = None
    previous=None; dropped=0; accepted=0; rejected=0
    with ExitStack() as stack:
        port=stack.enter_context(serial.Serial(args.port,args.baud,timeout=.15))
        if config:
            control = stack.enter_context(open_mdbu(args.mdbu_port))
            event_log = stack.enter_context((folder/'pi_reference_commands.csv').open('x',newline='',encoding='utf-8'))
            reference_steps = ReferenceSteps(control, config, event_log, args.f280_max_age_ms)
        data=writer(stack,folder/'msp.csv',MSP_KEYS+list(base_fields)+MSP_ENGINEERING+['raw'])
        extension=writer(stack,folder/'pi.csv',['run_id','sample_index']+pi_fields) if pi else None
        # Consume pre-start traffic so a long countdown cannot fill the USB/UART buffers.
        def discard_prestart_bytes():
            available = port.in_waiting
            if available:
                port.read(available)

        wait_for_start(args.start_at, while_armed=discard_prestart_bytes)
        port.reset_input_buffer()
        start=utc_now();t0=time.monotonic_ns(); deadline=t0+round(args.duration*1e9)
        buffer=b''
        while time.monotonic_ns()<deadline:
            piece=port.readline()
            now=time.monotonic_ns()
            if now>deadline:break
            buffer+=piece
            if not buffer.endswith(b'\n'):
                if len(buffer)>4096:
                    raise ValueError('MSP UART exceeded the expected line length without a terminator.')
                continue
            line=buffer.rstrip(b'\r\n').decode('ascii',errors='backslashreplace')
            buffer=b''
            if not line.startswith('BEMFZ,'):continue
            values=line.split(',')[1:]
            if len(values) not in (len(base_fields), regular_pi_count, handoff_pi_count, ann_pi_count) or not all(
                re.fullmatch(r'-?\d+', value) for value in values
            ):
                rejected+=1;print(f'[RAW REJECTED] {line}',flush=True);continue
            if (len(values) == handoff_pi_count) != args.startup_handoff:
                raise ValueError('MSP startup-handoff fields do not match the selected image. Check CCS Modules.')
            if (len(values) == ann_pi_count) != bool(args.ann_mode):
                raise ValueError('MSP ANN fields do not match the selected image. Check CCS Modules.')
            if args.ann_mode and int(values[regular_pi_count]) != args.ann_mode:
                raise ValueError('MSP ANN mode does not match the selected image. Check CCS Modules.')
            if len(values) == len(extended_fields):
                if int(values[len(base_fields)]) != int(pi):
                    raise ValueError('MSP reported the opposite control mode; verify the GUI mode and flashed build.')
            elif pi:
                raise ValueError('MSP frame lacks PI telemetry required for a speed PI capture.')
            # Older duty firmware omits the tail. Newer duty firmware retains
            # it in the raw frame while the common CSV header stays fixed.
            payload = dict(zip(extended_fields, values))
            previous,dropped=gap_counter(payload['tseq'],previous,dropped)
            derived=derive(payload,args,dropped)
            row=dict(run_id=args.run_id,sample_index=accepted,capture_start_utc=start,
                     timestamp_us=(now-t0)//1000,raw=line,encoder_reference_valid=int('speed_gt_rpm' in derived and int(payload['f280age'])>=0),
                     dropped_sample_counter=dropped,vdc_est_V=derived['vdc_est_V'],pwm_duty_cmd_pct=derived.get('pwm_duty_cmd_pct',''))
            row.update((key,payload[key]) for key in base_fields)
            data.writerow(row)
            if extension is not None:
                extension.writerow({'run_id':args.run_id,'sample_index':accepted,**{key:payload[key] for key in pi_fields}})
            if reference_steps:
                reference_steps.observe(payload, (now-t0)/1e9, accepted)
            accepted+=1
            if args.print_live:
                speed_label = 'bemf_raw_rpm' if payload['state'] == '7' else 'commutation_rpm'
                pi_status = ''
                if pi:
                    pi_status = (f" pi_filtered_rpm={payload['filtered_rpm']}"
                                 f" pi_feedback_valid={payload['speed_valid']}")
                    if args.startup_handoff:
                        pi_status += f" handoff={payload['startup_handoff_state']}"
                    if args.ann_mode:
                        pi_status += (f" ann_mode={payload['ann_mode']} ann_status={payload['ann_status']}"
                                      f" ann_trim_rpm={payload['ann_trim_rpm']}")
                print(f"[MSP] n={accepted} state={payload['state']} duty={payload['duty']} "
                      f"{speed_label}={payload['rpm']} encoder_relay_rpm={payload['f280rpm']}{pi_status}", flush=True)
    print(f'MSP accepted={accepted}, rejected={rejected}, detected sequence gaps={dropped}',flush=True)
    if not accepted:raise ValueError('No valid MSP BEMFZ samples in the scheduled interval.')
    if reference_steps:
        reference_steps.finish()
