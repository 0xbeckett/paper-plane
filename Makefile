.PHONY: all assets render assert clean full

# Smoke-scale full 45s short (default 768x432 @ 24fps). Assets are reused if present.
all:
	python3 paper_plane.py all

# Isolated art-gen ONLY: one clean papier-mache part per `beckett image` call.
assets:
	python3 paper_plane.py assets

# Deterministic code render -> output/paper_plane.mp4 (+ heartbeats every frame).
render:
	python3 paper_plane.py render

# Geometry + ffprobe assertions are the source of truth (no vision score).
assert:
	python3 paper_plane.py assert

# Higher-quality delivery cut (still deterministic, still one pass).
full:
	python3 paper_plane.py render --width 1280 --fps 24

clean:
	python3 paper_plane.py clean
