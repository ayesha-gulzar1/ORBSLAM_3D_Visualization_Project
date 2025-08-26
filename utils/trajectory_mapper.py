import json
import math
import numpy as np
from typing import Dict, List, Tuple, Any, Optional
from utils.logger import logger


class TrajectoryMapper:
    """Maps ORB-SLAM3 trajectory points to floor plan coordinates."""
    
    @staticmethod
    def map_trajectory_to_floor_plan(
        orbslam_trajectory: Dict[str, Any], 
        capture_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Map ORB-SLAM3 trajectory to floor plan pixel coordinates.
        
        Args:
            orbslam_trajectory: ORB-SLAM3 trajectory JSON data
            capture_data: Capture calibration data containing:
                - start_point_x, start_point_y: Start point on floor plan (pixels)
                - scale_pixels_per_meter: Pixels per meter conversion
                - rotation_degrees_offset: Rotation offset from calibration
        
        Returns:
            Dictionary with mapped trajectory and metadata
        """
        try:
            # Extract calibration parameters
            start_x = capture_data['start_point_x']  # 926.0
            start_y = capture_data['start_point_y']  # 666.0
            scale = capture_data['scale_pixels_per_meter']  # 26.96
            rotation_offset = math.radians(capture_data.get('rotation_degrees_offset', 0))
            
            logger.info(f"📍 Mapping trajectory: Start=({start_x}, {start_y}), Scale={scale:.2f} px/m")
            
            # Get trajectory points
            trajectory_points = orbslam_trajectory.get('keyframe_trajectory', [])
            if not trajectory_points:
                logger.warning("❌ No trajectory points found")
                return None
            
            # Process each trajectory point
            mapped_points = []
            floor_plan_bounds = {"min_x": float('inf'), "max_x": float('-inf'), 
                               "min_y": float('inf'), "max_y": float('-inf')}
            
            for point in trajectory_points:
                # Extract 3D position (ORB-SLAM3 direct format)
                x_meters = point['x']  # Direct access
                y_meters = point['y'] 
                z_meters = point['z']
                
                # Convert to floor plan coordinates
                floor_x, floor_y = TrajectoryMapper._convert_3d_to_floor_plan(
                    x_meters, y_meters, z_meters,
                    start_x, start_y, scale, rotation_offset
                )
                
                # Create mapped point
                mapped_point = {
                    "timestamp": point['timestamp'],
                    "original_3d": {
                        "x": x_meters,
                        "y": y_meters, 
                        "z": z_meters
                    },
                    "floor_plan_2d": {
                        "x": floor_x,
                        "y": floor_y
                    },
                    "orientation": point.get('orientation', {})
                }
                
                mapped_points.append(mapped_point)
                
                # Update bounds
                floor_plan_bounds["min_x"] = min(floor_plan_bounds["min_x"], floor_x)
                floor_plan_bounds["max_x"] = max(floor_plan_bounds["max_x"], floor_x)
                floor_plan_bounds["min_y"] = min(floor_plan_bounds["min_y"], floor_y)
                floor_plan_bounds["max_y"] = max(floor_plan_bounds["max_y"], floor_y)
            
            # Calculate path statistics
            total_distance_meters = TrajectoryMapper._calculate_path_distance(trajectory_points)
            path_bounds_meters = TrajectoryMapper._calculate_3d_bounds(trajectory_points)
            
            logger.info(f"✅ Mapped {len(mapped_points)} trajectory points to floor plan")
            
            return {
                "mapped_trajectory": mapped_points,
                "calibration_used": {
                    "start_point_pixels": {"x": start_x, "y": start_y},
                    "scale_pixels_per_meter": scale,
                    "rotation_degrees": math.degrees(rotation_offset)
                },
                "statistics": {
                    "total_points": len(mapped_points),
                    "total_distance_meters": total_distance_meters,
                    "path_duration_seconds": mapped_points[-1]['timestamp'] - mapped_points[0]['timestamp'] if mapped_points else 0,
                    "floor_plan_bounds_pixels": floor_plan_bounds,
                    "original_3d_bounds_meters": path_bounds_meters
                },
                "visualization_data": TrajectoryMapper._create_visualization_data(mapped_points)
            }
            
        except Exception as e:
            logger.error(f"❌ Trajectory mapping failed: {str(e)}")
            return None
    
    @staticmethod
    def _convert_3d_to_floor_plan(
        x_meters: float, y_meters: float, z_meters: float,
        start_x: float, start_y: float, scale: float, rotation_offset: float
    ) -> Tuple[float, float]:
        """Convert 3D ORB-SLAM coordinates to 2D floor plan pixel coordinates."""
        
        # Apply rotation if needed (from calibration)
        if rotation_offset != 0:
            cos_rot = math.cos(rotation_offset)
            sin_rot = math.sin(rotation_offset)
            x_rotated = x_meters * cos_rot - y_meters * sin_rot
            y_rotated = x_meters * sin_rot + y_meters * cos_rot
        else:
            x_rotated = x_meters
            y_rotated = y_meters
        
        # Convert meters to pixels and add to start point
        floor_x = start_x + (x_rotated * scale)
        floor_y = start_y + (y_rotated * scale)  # Note: Y might need flipping depending on coordinate system
        
        return floor_x, floor_y
    
    @staticmethod
    def _calculate_path_distance(trajectory_points: List[Dict]) -> float:
        """Calculate total path distance in meters."""
        total_distance = 0.0
        
        for i in range(1, len(trajectory_points)):
            prev_point = trajectory_points[i-1]  # Fixed: direct access
            curr_point = trajectory_points[i]    # Fixed: direct access
            
            dx = curr_point['x'] - prev_point['x']
            dy = curr_point['y'] - prev_point['y']
            dz = curr_point['z'] - prev_point['z']
            
            distance = math.sqrt(dx*dx + dy*dy + dz*dz)
            total_distance += distance
        
        return total_distance

    @staticmethod
    def _calculate_3d_bounds(trajectory_points: List[Dict]) -> Dict[str, float]:
        """Calculate bounding box of 3D trajectory."""
        if not trajectory_points:
            return {}
        
        x_coords = [p['x'] for p in trajectory_points]  # Fixed: direct access
        y_coords = [p['y'] for p in trajectory_points]  # Fixed: direct access
        z_coords = [p['z'] for p in trajectory_points]  # Fixed: direct access
        
        return {
            "x_min": min(x_coords), "x_max": max(x_coords),
            "y_min": min(y_coords), "y_max": max(y_coords), 
            "z_min": min(z_coords), "z_max": max(z_coords),
            "width_meters": max(x_coords) - min(x_coords),
            "height_meters": max(y_coords) - min(y_coords),
            "depth_meters": max(z_coords) - min(z_coords)
        }
        
    @staticmethod
    def _create_visualization_data(mapped_points: List[Dict]) -> Dict[str, Any]:
        """Create data for frontend visualization."""
        if not mapped_points:
            return {}
        
        # Extract just the floor plan coordinates for easy plotting
        path_coordinates = [
            {"x": point["floor_plan_2d"]["x"], "y": point["floor_plan_2d"]["y"]}
            for point in mapped_points
        ]
        
        # Create simplified path for performance (every 5th point)
        simplified_path = path_coordinates[::5] if len(path_coordinates) > 20 else path_coordinates
        
        return {
            "full_path": path_coordinates,
            "simplified_path": simplified_path,
            "start_point": path_coordinates[0] if path_coordinates else None,
            "end_point": path_coordinates[-1] if path_coordinates else None,
            "waypoints": path_coordinates[::len(path_coordinates)//10] if len(path_coordinates) > 10 else path_coordinates
        }
    
    @staticmethod
    def create_floor_plan_overlay_json(mapped_trajectory: Dict[str, Any], floor_plan_info: Dict[str, Any]) -> Dict[str, Any]:
        """Create complete floor plan overlay data for frontend."""
        return {
            "floor_plan": {
                "id": floor_plan_info.get("id"),
                "name": floor_plan_info.get("name"),
                "s3_url": floor_plan_info.get("s3_url"),
                "width_pixels": floor_plan_info.get("width_pixels"),
                "height_pixels": floor_plan_info.get("height_pixels")
            },
            "trajectory": mapped_trajectory,
            "overlay_instructions": {
                "coordinate_system": "top-left origin, x=right, y=down",
                "units": "pixels",
                "usage": "Plot path_coordinates on floor plan image"
            }
        }