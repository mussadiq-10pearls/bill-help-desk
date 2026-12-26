.PHONY: setup run test validate

setup:
	python -m pip install --upgrade pip
	python -m pip install -r requirements.txt pytest
	@test -f source/.env || cp source/.env.example source/.env

run:
	streamlit run source/app.py

test:
	pytest tests/

validate:
	python source/validate_submission.py --level1-template test/csv/level1.csv --level2-template test/csv/level2.csv