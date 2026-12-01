"""Example notebooks are committed without outputs.

They are run against real accounts, so saved output would publish balances and orders.
"""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NOTEBOOKS = sorted((ROOT / 'examples').glob('*.ipynb'))


@pytest.mark.parametrize('notebook', NOTEBOOKS, ids=lambda p: p.name)
def test_notebook_has_no_outputs(notebook: Path):
  cells = json.loads(notebook.read_text())['cells']
  dirty = [i for i, c in enumerate(cells) if c.get('outputs') or c.get('execution_count')]
  assert not dirty, f'{notebook.name}: clear the outputs of cells {dirty}'
