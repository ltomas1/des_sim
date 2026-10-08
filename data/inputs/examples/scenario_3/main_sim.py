import mosaik
import mosaik.util
import sys
import nest_asyncio
nest_asyncio.apply()
import logging
import json
from pathlib import Path
#setup the logger
logger = logging.getLogger("mosaik_logger")


PROJECT_ROOT = Path(__file__).resolve().parent # Goes up to the main repo folder
OUTPUT_PATH = PROJECT_ROOT / "data" / "outputs"

from des_sim.models import des_pv
STEP_SIZE = 60*15 # step size 15 minutes
HV = 10833.3 #Heating value of natural gas in Wh/m^3; standard cubic meter

def export2json(params_dict):
    filename = OUTPUT_PATH / 'used_params.json'
    with open(filename, 'w') as f:
        json.dump(params_dict, f, indent = 4)

def run_DES(params, collect=True, plot_graph=False):
    sim_config = {
        'EnergyTransformer' : {
            'python' : 'des_sim.models.EnergyTransformer_frame:TransformerSimulator',
        },
        'Boilersim_v2' : {
            'python' : 'des_sim.models.boiler_model_v2:TransformerSimulator'
        },
        'Chpsim_v2' : {
            'python' : 'des_sim.models.chp_model_v2:TransformerSimulator'
        },
        'CSV': {
            'python': 'mosaik_csv:CSV',
        },
        'CSV_writer': {
            'python': 'mosaik_csv_writer:CSVWriter'
        },
        'HeatPumpSim': {
            'python': 'mosaik_components.heatpump.Heat_Pump_mosaik:HeatPumpSimulator',
        },
        'HotWaterTankSim': {
            'python': 'mosaik_components.heatpump.hotwatertank.hotwatertank_mosaik:HotWaterTankSimulator',
        },
        'ControllerSim': {
            'python': 'des_sim.models.controller_mosaik:ControllerSimulator', 
        },
        'PVSim': {
                'python': 'mosaik_components.pv.pvsimulator:PVSimulator',
        },
        'Collector': {
                'python': 'des_sim.models.collector:Collector',
        },
        'BatterySim': {
                'python': 'des_sim.models.battery:BatterySimulator',
        },
    }
    
    # Create World
    
    world = mosaik.World(sim_config, mosaik_config={'addr':('127.0.0.1', 0)})
    START = '2022-01-01 00:00:00'
    END =  365*24*60*60 # one year in seconds

    # unpacking input params
    params_hp = params['hp']
    params_hwt = params['tank']
    params['ctrl']['tank'] = params['tank']
    init_vals_hwt0 = params['init_vals_tank']['init_vals_hwt0']
    init_vals_hwt1 = params['init_vals_tank']['init_vals_hwt1']
    init_vals_hwt2 = params['init_vals_tank']['init_vals_hwt2']
    params_chp = params['chp']
    params_boiler = params['boiler']
    params_pv = params['pv']
    params_bat = params['battery']

    # -----------------------------------------pv-------------------------------------------------------------------------------------
    #Standalone pvmodel-------------------------------------------------
    params['pv']["sim_start"] = START
    params['pv']['irradiation_data'] = str(PROJECT_ROOT / params['pv']['irradiation_data'])
    pv = des_pv.DES_PV(params_pv)
    pv_results = pv.sim() # getting the output path of the csv
    pv_csv = world.start('CSV', sim_start = START, datafile = pv_results)
    pv_mod = pv_csv.Data.create(1)
        
    # ----------------------Input data csv------------------------
    HEAT_LOAD_DATA = PROJECT_ROOT / "data" / "inputs" / "Input_kfw55_2_el.csv"
    # configure the simulator
    csv = world.start('CSV', sim_start=START, datafile=HEAT_LOAD_DATA)
    # Instantiate model
    heat_load = csv.HEATLOAD.create(1)

    # ------------------Output data storage-----------------------
    # configure the simulator
    csv_sim_writer = world.start('CSV_writer', start_date= START, date_format='%Y-%m-%d %H:%M:%S',
                                output_file=str(OUTPUT_PATH / 'DES_data.csv'))
    # Instantiate model
    collector = world.start('Collector')
    csv_writer = csv_sim_writer.CSVWriter(buff_size=15 * 60 * 60)
    col = collector.Collector()

    #-------------------------------------------------------------
    # configure other simulators
    heatpumpsim = world.start('HeatPumpSim', step_size=STEP_SIZE)
    hwtsim0 = world.start('HotWaterTankSim', step_size=STEP_SIZE, config={**params_hwt, "Tanknumber" : 0})
    hwtsim1 = world.start('HotWaterTankSim', step_size=STEP_SIZE,config={**params_hwt, "Tanknumber" : 1})
    hwtsim2 = world.start('HotWaterTankSim', step_size=STEP_SIZE, config={**params_hwt, "Tanknumber" : 2})
    ctrlsim = world.start('ControllerSim', step_size=STEP_SIZE, params = params['ctrl'])
    chpsim = world.start('Chpsim_v2', step_size = STEP_SIZE, params = params_chp)
    boilersim = world.start('Boilersim_v2', step_size = STEP_SIZE, params = params_boiler)
    batsim = world.start('BatterySim', step_size = STEP_SIZE, params = params_bat)
    
    # Instantiate other models
    heatpump = heatpumpsim.HeatPump.create(1, params=params_hp)
    chp = chpsim.Transformer.create(1, params=params_chp)
    hwts0 = hwtsim0.HotWaterTank.create(1, params=params_hwt, init_vals=init_vals_hwt0)
    hwts1 = hwtsim1.HotWaterTank.create(1, params=params_hwt, init_vals=init_vals_hwt1)
    hwts2 = hwtsim2.HotWaterTank.create(1, params=params_hwt, init_vals=init_vals_hwt2)
    ctrls = ctrlsim.Controller.create(1, params=params['ctrl'])
    boiler = boilersim.Transformer.create(1, params = params_boiler)
    battery = batsim.Battery.create(1, params = params_bat)
    # -------------------------------------------------------------Connect entities----------------------------------------------------------------------------

    world.connect(heat_load[0], ctrls[0], 'T_amb', ('Heat Demand [kW]', 'heat_demand'), ('Domestic hot water (kW)' ,  'dhw_demand'), ('Space heating (kW)', 'sh_demand')
                  , ('Timestamp', 'timestamp'), ('offset_Electricity Demand [kW]', 'pred_el_demand'))
    world.connect(pv_mod[0], ctrls[0], ('Power[w]', 'pv_gen'))

    """__________________________________________ hwts ___________________________________________________________________""" 

    world.connect(hwts0[0], ctrls[0], ('heat_out.T', 'tank_connections.tank0.heat_out_T'), 
              ('hp_out.T', 'hp_out_T'),('sensor_00.T', 'tank_temps.tank0.sensor_0'), ('heat_out2.T','tank_connections.tank0.heat_out2_T'), 
              ('sensor_01.T', 'tank_temps.tank0.sensor_1'),('heat_out2.F', 'tank_connections.tank0.heat_out2_F'), 
              ('sensor_02.T', 'tank_temps.tank0.sensor_2'),time_shifted=True, 
              initial_data={'heat_out.T':0, 'hp_out.T':0, 'sensor_00.T':0, 
                            'heat_out2.T' : 0, 'heat_out2.F':0})

    world.connect(ctrls[0], hwts0[0], 
              ('tank_connections.tank0.heat_out_F', 'heat_out.F'),
              ('tank_connections.tank0.heat_out_T', 'heat_out.T'),
              ('tank_connections.tank0.heat_in_F', 'heat_in.F'),
              ('tank_connections.tank0.heat_in_T', 'heat_in.T'),
              ('tank_connections.tank0.heat_out2_F', 'heat_out2.F'),
              ('hwt0_hr_1', 'hr_1.P_th_set'))

    world.connect(hwts1[0], ctrls[0], 
              ('heat_out.T', 'tank_connections.tank1.heat_out_T'),('T_mean', 'T_mean_hwt'), 
              ('mass', 'hwt_mass'),('sensor_02.T', 'tank_temps.tank1.sensor_2'),
              ('hp_out.T', 'tank_connections.tank1.hp_out_T'),('heat_out2.T','tank_connections.tank1.heat_out2_T'),
              ('heat_out2.F', 'tank_connections.tank1.heat_out2_F'),('sensor_01.T', 'tank_temps.tank1.sensor_1'),
              time_shifted=True, 
              initial_data={'heat_out.T':0, 'heat_out2.T':0,'T_mean':0, 'mass':0, 
                            'sensor_02.T':0, 'hp_out.T':0})

    world.connect(ctrls[0], hwts1[0], 
              ('tank_connections.tank1.hp_out_F', 'hp_out.F'),('tank_connections.tank1.heat_out_T', 'heat_out.T'), 
              ('tank_connections.tank1.heat_out_F', 'heat_out.F'),('tank_connections.tank1.heat_out2_F', 'heat_out2.F'),
              ('tank_connections.tank1.hp_out_T','hp_out.T'), ('hwt1_hr_1', 'hr_1.P_th_set'), 
              ('tank_connections.tank1.heat_in_F', 'heat_in.F'), ('tank_connections.tank1.heat_in_T', 'heat_in.T'))

    world.connect(ctrls[0], hwts2[0], 
              ('tank_connections.tank2.hp_out_T', 'hp_out.T'),('tank_connections.tank2.hp_out_F', 'hp_out.F'),
              ('tank_connections.tank2.heat_out_F', 'heat_out.F'),('tank_connections.tank2.heat_out2_F', 'heat_out2.F'),
              ('T_amb', 'T_env'), ('hwt2_hr_1', 'hr_1.P_th_set'),('tank_connections.tank2.heat_in_F', 'heat_in.F'),
              ('tank_connections.tank2.heat_in_T', 'heat_in.T'),
              time_shifted=True,
              initial_data={'tank_connections.tank2.heat_out_F': 0, 
                            'T_amb': 0, 
                            'tank_connections.tank2.hp_out_T':0, 
                            'tank_connections.tank2.hp_out_F':0, 
                            'tank_connections.tank2.heat_out2_F':0, 
                            'hwt2_hr_1':0,
                            'tank_connections.tank2.heat_in_T':0,
                            'tank_connections.tank2.heat_in_F':0
                            })

    
    world.connect(hwts2[0], ctrls[0], ('heat_out.T', 'tank_connections.tank2.heat_out_T'), 
              ('heat_out.F', 'tank_connections.tank2.heat_out_F'), 
              ('sensor_00.T', 'tank_temps.tank2.sensor_0'),('sensor_02.T', 'tank_temps.tank2.sensor_2'), 
              ('heat_out2.T','tank_connections.tank2.heat_out2_T'),('heat_out2.F', 'tank_connections.tank2.heat_out2_F'), 
              ('sensor_01.T', 'tank_temps.tank2.sensor_1'))
 

    """__________________________________________Boiler_______________________________________________________________________"""

    world.connect(hwts2[0], boiler[0], ('sensor_00.T', 'temp_in'))
    world.connect(boiler[0], hwts2[0], ('temp_out', 'boiler_in.T'), ('mdot','boiler_in.F'), ('mdot_neg', 'boiler_out.F'),
                    time_shifted=True, initial_data={'temp_out': 20, 'mdot':0, 'mdot_neg':0})
    
    world.connect(boiler[0], ctrls[0], ('P_th', 'generators.boiler_supply'), ('uptime','boiler_uptime'),
                )
    
    world.connect(ctrls[0], boiler[0], ('generators.boiler_demand', 'Q_demand'), ('generators.boiler_status', 'status'),
                time_shifted=True,
                initial_data={'generators.boiler_demand': 0})


    """__________________________________________CHP__________________________________"""  
    
    world.connect(hwts2[0], chp[0], ('sensor_00.T', 'temp_in'))
    world.connect(chp[0], hwts2[0], ('temp_out', 'chp_in.T'), ('mdot','chp_in.F'), ('mdot_neg', 'chp_out.F'),
                    time_shifted=True, initial_data={'temp_out': 20, 'mdot':0, 'mdot_neg':0})

    world.connect(chp[0], ctrls[0], ('P_th', 'generators.chp_supply'), ('uptime', 'chp_uptime'), ('P_el', 'chp_el'),
               ) 

    world.connect(ctrls[0], chp[0], ('generators.chp_demand', 'Q_demand'), ('generators.chp_status' , 'status'),
                time_shifted=True,
                initial_data={'generators.chp_demand': 0, 'generators.chp_status': 'off'}
                )

    """__________________________________________ heat pump ___________________________________________________________________""" 

    world.connect(heatpump[0], ctrls[0], ('Q_Supplied', 'generators.hp_supply'), ('on_fraction', 'hp_on_fraction'),
                ('cond_m', 'hp_cond_m'), ('P_Required','HP_P_Required'))

    world.connect(ctrls[0], heatpump[0], ('generators.hp_demand', 'Q_Demand'),
                'T_amb', 'heat_source_T', time_shifted=True,
                initial_data={'generators.hp_demand': 0, 'T_amb': 5, 'heat_source_T': 5})

    world.connect(hwts0[0], heatpump[0], ('hp_out.T', 'cond_in_T'),
                time_shifted=True, initial_data={'hp_out.T':0}
                )

    world.connect(heatpump[0], hwts0[0], ('cond_m_neg', 'hp_out.F'),
                )

    world.connect(heatpump[0], hwts1[0], ('cons_T', 'hp_in.T'), ('cond_m', 'hp_in.F'),
                )
    world.connect(heatpump[0], ctrls[0], ('cond_m_neg', 'tank_connections.tank0.hp_out_F'), ('cond_m', 'tank_connections.tank1.hp_in_F'),)

    """__________________________________________ battery ___________________________________________________________________""" 

    world.connect(battery[0], ctrls[0], ('soc', 'battery_soc'), time_shifted=True, initial_data={'soc': 50})
    
    world.connect(ctrls[0], battery[0], ('charge_battery', 'P_el_in'), ('discharge_battery', 'P_el_out'))

    """__________________________________________ CSV ___________________________________________________________________""" 
    # connect everything to the csv writer
    world.connect(heat_load[0], csv_writer, 'T_amb', 'Heat Demand [kW]', 'Domestic hot water (kW)', 'Space heating (kW)')
    world.connect(heatpump[0], csv_writer, 'Q_Demand', 'Q_Supplied', 'T_amb', 'heat_source_T', 'cons_T',
                'P_Required',
                'COP', 'cond_m', 'cond_in_T', 'on_fraction','Q_evap')

    world.connect(ctrls[0], csv_writer, 'heat_demand', 'heat_supply', 'generators.hp_demand', 'generators.hp_supply',
                'generators.chp_demand', 'generators.chp_supply', 'sh_supply', 'dhw_supply', 
                 'pv_gen',
                 'IdealHrodsum', 'generators.boiler_demand', 'chp_uptime', 'req_shTsup', 'dch_power')

    world.connect(hwts0[0], csv_writer, 'sensor_00.T', 'sensor_01.T', 'sensor_02.T', 
                'heat_out.T', 'heat_out.F', 'hp_in.T', 'hp_in.F', 'hp_out.T',
                'hp_out.F', 'heat_in.T', 'heat_in.F','heat_out2.F', 'heat_out2.T',
                'T_mean')

    world.connect(hwts1[0], csv_writer, 'sensor_00.T', 'sensor_01.T', 'sensor_02.T', 
                'heat_out.T', 'heat_out.F', 'hp_in.T', 'hp_in.F', 'hp_out.T',
                'hp_out.F', 'heat_in.T', 'heat_in.F', 'heat_out2.F', 'heat_out2.T',
                'T_mean')

    world.connect(hwts2[0], csv_writer, 'sensor_00.T', 'sensor_01.T', 'sensor_02.T', 
                'heat_out.T', 'heat_out.F', 'hp_in.T', 'hp_in.F', 'hp_out.T',
                'hp_out.F', 'heat_in.T', 'heat_in.F',
                'T_mean', 'hr_1.P_th', 'heat_out2.F', 'heat_out2.T')

    world.connect(chp[0], csv_writer,  'P_th', 'mdot', 'mdot_neg', 'temp_in', 'Q_demand', 'temp_out',
                    'P_el', 'uptime'
                  )  
    world.connect(boiler[0], csv_writer, 'P_th', 'Q_demand', 'temp_out', 'mdot')   

    world.connect(battery[0], csv_writer, 'soc', 'P_el_in', 'P_el_out')

    world.connect(pv_mod[0], csv_writer, 'Power[w]')

    # auto-connect *all* source attributes to collector
    def connect_all_attrs(world, src_sim, src_entities, collector_ent):
        for e in src_entities:
            model = e.type
            attrs = src_sim.meta['models'][model]['attrs']  # list of attribute names
            if attrs:
                world.connect(e, collector_ent, *attrs)     # connect each attr by name
                
    connect_all_attrs(world, boilersim, boiler, col)
    connect_all_attrs(world, chpsim, chp, col)
    connect_all_attrs(world, ctrlsim, ctrls, col)
    connect_all_attrs(world, heatpumpsim, heatpump, col)
    connect_all_attrs(world, batsim, battery, col)
    # connect_all_attrs(world, hwtsim0, hwts0, col)
    # connect_all_attrs(world, hwtsim1, hwts1, col)
    # connect_all_attrs(world, hwtsim2, hwts2, col)    
    connect_all_attrs(world, csv, heat_load, col)
    
    """__________________________________________ world run _______________________________________________________________________________________________________________"""

    
    # To start heatpump as first simulator
    world.set_initial_event(heatpump[0].sid)
    
    data = None
    if collect == True:
        data = collector.dump() 

    # Run simulation
    world.run(until=END)

    # plot the data flow
    if plot_graph == True:
        mosaik.util.plot_dataflow_graph(world, folder=str(PROJECT_ROOT / 'data' / 'outputs'), show_plot=False)

    return data
    
    #logger message
    # logger.info(f"Scenario successfully simulated : {hash_prefix}.") #It is possible to have different logger levels depending on how important the information of the logger is.
    # Levels are (debug, info, warning, error)
    # print(f'\n output : {hash_prefix, prefix}')
    # export2json(params) #Exporting current parameters to a json, to be available to compare in next iteration.
    
    #warning log
    # logger.warning("Result of the simulation is:" +str(result))

    

# def pvsim():
#     pvlib_model.sim()

    

if __name__ == "__main__":  

    filename = 'input_params.json'
    input_path = PROJECT_ROOT / "data" / "inputs" / filename
    with input_path.open("r", encoding="utf-8") as f:
        params = json.load(f)
    
    run_DES(params)
    
    # pvsim()
# import cProfile
# import pstats
# cProfile.run('run_DES()', 'profile_output') 
# p = pstats.Stats('profile_output')
