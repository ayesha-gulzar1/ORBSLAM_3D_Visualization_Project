import cv2
import numpy as np
import os

print("=== RAW COORDINATE PLOTTING - NO CALCULATIONS ===")

# --- Just the RAW frontend coordinates user clicked ---
# user_clicked_points = {
#     "start_point": {"x": 904.0, "y": 674.0},
#     "grid_point_1": {"x": 1161.775412771892, "y": 325.74981587476935},
#     "grid_point_2": {"x": 1159.7263518591838, "y": 670.0765309874569}
# }
# Your exact user clicked points from the payload
user_clicked_points = {
    "start_point": {"x": 917.0, "y": 684.0},
    "grid_point_1": {"x": 911.8009268897181, "y": 236.25641278681638},
    "grid_point_2": {"x": 1084.1485797028524, "y": 230.6968110831669}
}

print(f"User clicked {len(user_clicked_points)} points")

# --- Load floor plan image (however you have it) ---
image_path = 'floor_plan.png'  # Change to your image path

# Try to load image
if os.path.exists(image_path):
    print(f"Loading: {image_path}")
    image = cv2.imread(image_path)
else:
    print(f"Image not found. Creating from PDF...")
    # Quick PDF conversion if needed
    import fitz
    pdf_path = 'LEVEL 2.pdf'
    pdf_doc = fitz.open(pdf_path)
    page = pdf_doc[0]
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))  # Any resolution
    image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    image = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
    cv2.imwrite(image_path, image)
    print(f"Created and saved: {image_path}")

height, width = image.shape[:2]
print(f"Floor plan dimensions: {width} x {height}")

# --- Plot the points EXACTLY where user clicked (RAW coordinates) ---
print(f"\nPlotting points at RAW frontend coordinates...")

for point_name, coords in user_clicked_points.items():
    # Use coordinates EXACTLY as user clicked - NO MATH!
    x = int(coords["x"])  # Just convert to integer
    y = int(coords["y"])  # Just convert to integer
    
    print(f"Plotting {point_name} at ({x}, {y})")
    
    # Check if point is within image
    if 0 <= x < width and 0 <= y < height:
        # Draw a simple red cross
        cv2.line(image, (x-20, y), (x+20, y), (0, 0, 255), 3)  # Horizontal line
        cv2.line(image, (x, y-20), (x, y+20), (0, 0, 255), 3)  # Vertical line
        
        # Draw a circle around it
        cv2.circle(image, (x, y), 15, (0, 0, 255), 2)
        
        # Add point name as label
        cv2.putText(image, point_name, (x + 25, y - 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 255), 2)
        
        print(f"  ✓ Successfully plotted at ({x}, {y})")
    else:
        print(f"  ✗ Point ({x}, {y}) is outside image bounds ({width}x{height})")

# --- Save result ---
output_path = 'floor_plan_with_raw_points.png'
cv2.imwrite(output_path, image)

print(f"\n✓ DONE!")
print(f"✓ Saved result as: {output_path}")
print(f"✓ Points plotted exactly where user clicked - no calculations!")

# Show summary
print(f"\nSUMMARY:")
print(f"  Image size: {width} x {height}")
print(f"  Points plotted: {len(user_clicked_points)}")
print(f"  Method: Direct coordinate mapping (no transformations)")