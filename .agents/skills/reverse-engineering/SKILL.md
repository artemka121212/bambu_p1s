---
name: reverse-engineering
description: >-
  Photo-to-CAD reverse engineering using printable A4 ArUco calibration mats, OpenCV
  homography perspective rectification (10 px/mm), caliper pixel scaling, analytic build123d
  reconstruction (No-Raster), and 0.60 mm physical silhouette test gauges via scripts/reverse_engineer.py.
---

# Photo-to-CAD Reverse Engineering Skill

Recreates broken brackets, mounts, adapters, and gaskets from phone photos + caliper measurements using [reverse_engineer.py](..\..\..\scripts\reverse_engineer.py).

## 4-Stage Workflow

1. **Print the 1:1 ArUco Calibration Mat**:
   ```powershell
   python scripts\reverse_engineer.py calibration-sheet --out-pdf "output\aruco_a4_calibration_mat.pdf"
   ```
   Print at `100%` scale (`No Scaling`) and verify the `100.0 mm` scale bar.
2. **Rectify Photo to Exact Millimeter Blueprint (`10 px/mm`)**:
   ```powershell
   python scripts\reverse_engineer.py rectify "photo.jpg" --out "projects\my_fix\previews\blueprint.png"
   # Or without ArUco mat using two known pixel points & caliper measurement:
   python scripts\reverse_engineer.py rectify "photo.jpg" --caliper-px 120,400,840,400 --caliper-mm 72.0
   ```
3. **Analytic `build123d` Modeling (2D Visual Gate First)**:
   - Inspect the rectified `10 px/mm` millimeter grid PNG via `read_file`, extract exact coordinates/radii/hole centers, and build clean parametric B-rep geometry in `build123d` (**never** use `cv2.findContours` raster tracing!).
4. **3-Minute Physical Silhouette Gauge (`0.60 mm`, 3 layers)**:
   ```powershell
   python scripts\reverse_engineer.py silhouette-gauge "projects\my_fix\models\part.step" --z 2.0 --thickness 0.60
   ```
   Print the `0.60 mm` flat gauge and hold it against the real physical object to verify hole spacing and contour clearance before printing the full housing.
