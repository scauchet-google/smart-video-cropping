import math
from typing import List

class OneEuroFilter:
    def __init__(self, t0, x0, dx0=0.0, min_cutoff=1.0, beta=0.0, d_cutoff=1.0):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x_prev = x0
        self.dx_prev = dx0
        self.t_prev = t0

    def smoothing_factor(self, t_e, cutoff):
        r = 2 * math.pi * cutoff * t_e
        return r / (r + 1)

    def __call__(self, t, x):
        t_e = t - self.t_prev
        if t_e <= 0.0: return x
        
        # Calculate velocity
        dx = (x - self.x_prev) / t_e
        
        # Smooth velocity
        alpha_d = self.smoothing_factor(t_e, self.d_cutoff)
        dx_hat = alpha_d * dx + (1.0 - alpha_d) * self.dx_prev
        
        # Calculate cutoff frequency based on velocity
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        
        # Smooth position
        alpha = self.smoothing_factor(t_e, cutoff)
        x_hat = alpha * x + (1.0 - alpha) * self.x_prev
        
        # Update states
        self.x_prev = x_hat
        self.dx_prev = dx_hat
        self.t_prev = t
        
        return x_hat

def generate_ffmpeg_expression(trajectories: List[dict], crop_width: int, source_width: int) -> str:
    if not trajectories:
        return f"crop=w={crop_width}:h=ih:x=0:y=0"
        
    # 1. Apply OneEuroFilter to smooth the raw trajectories
    smoothed_trajectories = []
    filter_1e = None
    
    for pt in trajectories:
        t = pt['t']
        x = pt['v_x']
        
        # Reset filter on massive time gaps (e.g. shot cuts or missing tracking)
        if filter_1e is None or (smoothed_trajectories and t - smoothed_trajectories[-1]['t'] > 1.0):
            filter_1e = OneEuroFilter(t0=t, x0=x, min_cutoff=0.5, beta=0.2, d_cutoff=1.0)
            smoothed_x = x
        else:
            smoothed_x = filter_1e(t, x)
            
        smoothed_trajectories.append({"t": t, "v_x": smoothed_x})
        
    # 2. Build Linear Interpolation Piecewise Function
    expr_parts = []
    for i in range(len(smoothed_trajectories) - 1):
        t1, x1 = smoothed_trajectories[i]['t'], smoothed_trajectories[i]['v_x']
        t2, x2 = smoothed_trajectories[i+1]['t'], smoothed_trajectories[i+1]['v_x']
        
        # Clamp coordinates so crop window never leaves the video frame
        x1_c = max(0, min(x1 - (crop_width/2), source_width - crop_width))
        x2_c = max(0, min(x2 - (crop_width/2), source_width - crop_width))
        
        if t2 > t1:
            # Linear interpolation formula: x1 + (x2 - x1) * (t - t1) / (t2 - t1)
            lerp = f"({x1_c}+({x2_c}-{x1_c})*(t-{t1})/({t2}-{t1}))"
            # Use gte and lt to strictly prevent double-counting exactly at boundary timestamps
            condition = f"(gte(t,{t1})*lt(t,{t2}))"
            expr_parts.append(f"({condition}*{lerp})")

    # Add the final frame handler to keep it static at the end
    t_end = smoothed_trajectories[-1]['t']
    x_end = smoothed_trajectories[-1]['v_x']
    x_end_c = max(0, min(x_end - (crop_width/2), source_width - crop_width))
    expr_parts.append(f"(gte(t,{t_end})*{x_end_c})")
    
    # Also handle the beginning before the first keyframe (if any)
    t_start = smoothed_trajectories[0]['t']
    x_start_c = max(0, min(smoothed_trajectories[0]['v_x'] - (crop_width/2), source_width - crop_width))
    expr_parts.append(f"(lt(t,{t_start})*{x_start_c})")

    compiled_expr = "+".join(expr_parts)
    return f"crop=w={crop_width}:h=ih:x='{compiled_expr}':y=0"
