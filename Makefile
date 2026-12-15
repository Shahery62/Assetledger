.PHONY: test demo serve docker

test:
	PYTHONPATH=src python3 -m unittest discover -s tests -v

demo:
	PYTHONPATH=src python3 -m assetledger.cli init --seed
	PYTHONPATH=src python3 -m assetledger.cli serve --port 8000

serve:
	PYTHONPATH=src python3 -m assetledger.cli serve --port 8000

docker:
	docker build -t assetledger .
	docker run --rm -p 8000:8000 -v assetledger_data:/data assetledger
