# unblocked/views.py
#
# This view function handles the core logic. It runs the simulation,
# prepares the data, and passes it to the HTML template.

import json
import random
import osmnx as ox
import networkx as nx
from django.shortcuts import render

# --- SIMULATION LOGIC & HELPER FUNCTIONS ---
# These functions are copied from your traffic_management_system_final script.
# They are responsible for running the simulation and are now part of the Django backend.

# Configuration Parameters
LAT, LON = -1.29, 36.79  # Approximate central coordinates for Kilimani, Nairobi
RADIUS_METERS = 1000     # Radius for fetching the road network
TIME_STEP_SECONDS = 10   # Each simulation step represents 10 seconds

# Traffic Management Parameters
MAX_WAIT_TIME_SECONDS = 90  # Tier 1: If a road waits longer than this, it gets a guaranteed green
ARTERIAL_BONUS = 5          # Tier 2: Bonus points for arterial roads in Go-Score
MAX_QUEUE_PENALTY = 5       # Tier 2: Max penalty for long queues
MAX_RECENCY_PENALTY = 3     # Tier 2: Max penalty for recently favored roads
RECENCY_PENALTY_DECAY_THRESHOLD_1 = 30 # Seconds, full penalty if green within this time
RECENCY_PENALTY_DECAY_THRESHOLD_2 = 60 # Seconds, half penalty if green within this time

def get_arterial_status(highway_tag):
    """Determines if a road is arterial based on its OSM highway tag."""
    arterial_types = ['motorway', 'trunk', 'primary', 'motorway_link', 'trunk_link', 'primary_link']
    return highway_tag in arterial_types

def calculate_outflow_potential(edge_data):
    """
    Estimates the maximum outflow rate (cars/time_step) for an edge.
    Handles various data types for 'lanes' and 'maxspeed' from OSMnx.
    """
    lanes = edge_data.get('lanes', 1)
    if isinstance(lanes, list):
        lanes = int(lanes[0]) if lanes else 1
    else:
        lanes = int(lanes)

    speed_kmh = edge_data.get('maxspeed', 30)
    if isinstance(speed_kmh, list):
        speed_kmh = int(speed_kmh[0]) if speed_kmh else 30
    else:
        speed_kmh = int(speed_kmh)

    speed_mps = speed_kmh * 1000 / 3600
    
    cars_per_second_per_lane = speed_mps / 7
    
    return cars_per_second_per_lane * lanes * TIME_STEP_SECONDS

def initialize_edge_traffic_data(G):
    """
    Adds initial traffic data attributes to each edge in the graph.
    This prepares the graph for the simulation.
    """
    for u, v, k, data in G.edges(keys=True, data=True):
        length_meters = data.get('length', 10)
        lanes = data.get('lanes', 1)
        if isinstance(lanes, list):
            lanes = int(lanes[0]) if lanes else 1
        else:
            lanes = int(lanes)
        data['capacity'] = max(1, int((length_meters / 100) * lanes * 10))

        data['current_cars'] = random.randint(0, int(data['capacity'] * 0.5))
        data['inflow_rate'] = random.uniform(0.1, 1.5)
        data['outflow_rate_potential'] = calculate_outflow_potential(data)
        data['is_arterial'] = get_arterial_status(data.get('highway', ''))
        data['queue_length'] = 0
        data['last_green_time'] = -MAX_WAIT_TIME_SECONDS * 2
        data['is_green'] = False

    return G

def calculate_go_score(edge_data, current_sim_time):
    """
    Calculates the 'Go-Score' for a given edge based on its current state.
    """
    capacity = edge_data['capacity']
    current_cars = edge_data['current_cars']
    inflow_rate = edge_data['inflow_rate']
    outflow_potential = edge_data['outflow_rate_potential']
    queue_length = edge_data['queue_length']
    time_since_last_green = current_sim_time - edge_data['last_green_time']

    c_score = 0.01
    if capacity > 0:
        c_score = min(10.0, max(0.01, (capacity - current_cars) / (inflow_rate + 0.1) * (outflow_potential / 30.0)))
    
    a_bonus = ARTERIAL_BONUS if edge_data['is_arterial'] else 0
    q_penalty = min(MAX_QUEUE_PENALTY, queue_length / 5)

    r_penalty = 0
    if time_since_last_green < RECENCY_PENALTY_DECAY_THRESHOLD_1:
        r_penalty = MAX_RECENCY_PENALTY
    elif time_since_last_green < RECENCY_PENALTY_DECAY_THRESHOLD_2:
        r_penalty = MAX_RECENCY_PENALTY * 0.5

    go_score = c_score + a_bonus - q_penalty - r_penalty
    return go_score

def update_traffic_and_queues(G, is_green_status):
    """
    Simulates traffic movement on all edges for one time step.
    """
    for i, (u, v, k, data) in enumerate(G.edges(keys=True, data=True)):
        data['current_cars'] += data['inflow_rate']

        if is_green_status[i]:
            cars_cleared_from_queue = min(data['queue_length'], data['outflow_rate_potential'])
            data['queue_length'] -= cars_cleared_from_queue
            remaining_outflow_potential = data['outflow_rate_potential'] - cars_cleared_from_queue

            cars_cleared_from_road = min(data['current_cars'], remaining_outflow_potential)
            data['current_cars'] -= cars_cleared_from_road
        
        if data['current_cars'] > data['capacity']:
            data['queue_length'] += (data['current_cars'] - data['capacity'])
            data['current_cars'] = data['capacity']

        data['current_cars'] = max(0, data['current_cars'])
        data['queue_length'] = max(0, data['queue_length'])

def manage_intersections(G, intersections, current_sim_time):
    """
    Manages traffic lights at all intersections using the two-tiered decision process.
    """
    decisions = {}
    for node_id in intersections:
        incoming_edges = []
        for u, v, k, data in G.in_edges(node_id, keys=True, data=True):
            incoming_edges.append(((u, v, k), data))

        if not incoming_edges:
            continue

        for (u, v, k), data in incoming_edges:
            data['is_green'] = False
        
        # --- Tier 1: Guaranteed Service (Fairness Check) ---
        fairness_candidate = None
        longest_wait_time = -1
        for (u, v, k), data in incoming_edges:
            if (data['current_cars'] + data['queue_length'] > 0) and \
               (current_sim_time - data['last_green_time'] >= MAX_WAIT_TIME_SECONDS):
                if (current_sim_time - data['last_green_time']) > longest_wait_time:
                    longest_wait_time = current_sim_time - data['last_green_time']
                    fairness_candidate = ((u, v, k), data)
        
        if fairness_candidate:
            edge_key, edge_data = fairness_candidate
            edge_data['is_green'] = True
            edge_data['last_green_time'] = current_sim_time 
            decisions[node_id] = {'type': 'FAIRNESS', 'edge_key': edge_key, 'queue': edge_data['queue_length']}
            continue

        # --- Tier 2: Weighted Optimization (Go-Score) ---
        best_go_score = -float('inf')
        best_edge_for_green = None
        for (u, v, k), data in incoming_edges:
            if data['current_cars'] + data['queue_length'] > 0:
                data['go_score'] = calculate_go_score(data, current_sim_time)
                if data['go_score'] > best_go_score:
                    best_go_score = data['go_score']
                    best_edge_for_green = ((u, v, k), data)

        if best_edge_for_green:
            edge_key, edge_data = best_edge_for_green
            edge_data['is_green'] = True
            edge_data['last_green_time'] = current_sim_time
            decisions[node_id] = {'type': 'OPTIMAL', 'edge_key': edge_key, 'queue': edge_data['queue_length']}

    return decisions

def run_simulation(G, intersections, max_steps):
    """
    Runs the full simulation and stores the results for animation.
    This function does not plot anything, only computes.
    """
    history = []
    
    # We need to include the node coordinates for the frontend to draw the graph
    nodes, edges = ox.graph_to_gdfs(G)
    nodes_coords = {node_id: {'x': nodes.loc[node_id].x, 'y': nodes.loc[node_id].y} for node_id in nodes.index}
    
    # Initial state (step 0)
    edge_states = []
    for u, v, k, data in G.edges(keys=True, data=True):
        edge_states.append({
            'start_node': u,
            'end_node': v,
            'congestion': (data['current_cars'] + data['queue_length']) / data['capacity'] if data['capacity'] > 0 else 0,
            'is_green': data['is_green'],
            'geometry': [(p[0], p[1]) for p in data['geometry'].coords] if 'geometry' in data and data['geometry'] else None
        })

    history.append({'time': 0, 'edge_states': edge_states, 'decisions': {}})
    
    # Simulation loop
    for sim_step in range(1, max_steps + 1):
        current_sim_time = sim_step * TIME_STEP_SECONDS
        
        # Get the green light status from the previous step's decisions
        prev_green_status = [G.edges[(u, v, k)]['is_green'] for u, v, k in G.edges(keys=True)]
        
        update_traffic_and_queues(G, prev_green_status)
        new_decisions = manage_intersections(G, intersections, current_sim_time)
        
        edge_states_this_step = []
        for u, v, k, data in G.edges(keys=True, data=True):
            edge_states_this_step.append({
                'start_node': u,
                'end_node': v,
                'congestion': min(1.0, (data['current_cars'] + data['queue_length']) / data['capacity'] if data['capacity'] > 0 else 0),
                'is_green': data['is_green'],
                'geometry': [(p[0], p[1]) for p in data['geometry'].coords] if 'geometry' in data and data['geometry'] else None
            })
            
        history.append({'time': sim_step, 'edge_states': edge_states_this_step, 'decisions': new_decisions})
    
    return {'nodes': nodes_coords, 'history': history}

# --- END OF SIMULATION LOGIC ---


def index(request):
    """
    The main view for the 'Unblocked' app.

    1. Runs the simulation.
    2. Converts the simulation data to a JSON string.
    3. Renders the index.html template, passing the JSON data to it.
    """
    MAX_SIMULATION_STEPS = 100 # Define the number of steps for the simulation
    
    # Get the road network
    G = ox.graph_from_point((LAT, LON), dist=RADIUS_METERS, network_type="drive")
    G = initialize_edge_traffic_data(G)
    intersections = [node for node, degree in G.degree() if degree > 2]
    
    # Run the simulation using your core logic
    simulation_result = run_simulation(G, intersections, MAX_SIMULATION_STEPS)

    # Convert the Python data to a JSON string
    simulation_json = json.dumps(simulation_result)

    # Render the template and pass the JSON data as a context variable
    context = {
        'simulation_data': simulation_json
    }
    return render(request, 'unblockedf/index.html', context)
