"""hb.get_overlap_areas_of_lattice_cells_on_grid: planar overlap of WGS84 lattice cells with a projected grid, with every source id accounted for."""
import numpy as np
import pandas as pd
import pyproj
import pytest

import hazelbean as hb
from hazelbean.spatial_projection import _check_overlap_conservation

# A 0.01-degree lattice over lon -2..1, lat 8..6 (Ghana), and a 5 x 5 grid of 2 km Equal Earth cells whose
# north-west corner is at lon -1.95, lat 7.95. Source block rows/cols 4..15 covers the whole grid and spills past it.
SOURCE_GT, SOURCE_SHAPE = (-2.0, 0.01, 0.0, 8.0, 0.0, -0.01), (200, 300)
TARGET_CRS, TARGET_CELL, TARGET_SHAPE = 'EPSG:8857', 2000.0, (5, 5)
_x0, _y0 = pyproj.Transformer.from_crs('EPSG:4326', TARGET_CRS, always_xy=True).transform(-1.95, 7.95)
TARGET_GT = (_x0, TARGET_CELL, 0.0, _y0, 0.0, -TARGET_CELL)
BLOCK_IDS = np.array([r * 300 + c for r in range(4, 16) for c in range(4, 16)])
FAR_ID = 150 * 300 + 250  # lon 0.5, lat 6.5: wholly outside the grid


def overlap(ids, **kwargs):
    return hb.get_overlap_areas_of_lattice_cells_on_grid(ids, SOURCE_GT, SOURCE_SHAPE, TARGET_GT, TARGET_SHAPE, TARGET_CRS, **kwargs)


@pytest.fixture(scope='module')
def block_result():
    return overlap(np.concatenate([[0, FAR_ID], BLOCK_IDS]))


@pytest.mark.unit
class TestLatticeOverlapAreas:
    @pytest.mark.parametrize('change', [
        {'source_ids': [-1]},
        {'source_ids': [200 * 300]},
        {'source_ids': [5, 5]},
        {'source_ids': [1.5]},
        {'source_ids': [[1, 2]]},
        {'source_geotransform': (-2.0, 0.01, 0.001, 8.0, 0.0, -0.01)},
        {'target_geotransform': (_x0, TARGET_CELL, 0.0, _y0, 5.0, -TARGET_CELL)},
        {'target_geotransform': (np.nan, TARGET_CELL, 0.0, _y0, 0.0, -TARGET_CELL)},
        {'source_shape': (0, 300)},
        {'target_shape': (5, -1)},
        {'target_crs': 'EPSG:4326'},
        {'target_crs': 'EPSG:2227'},
        {'target_crs': 'not a crs'},
        {'source_geotransform': (-180.0, 0.01, 0.0, 90.0, 0.0, -0.01), 'source_shape': (100, 100), 'source_ids': [3]},
        {'source_geotransform': (179.0, 0.01, 0.0, 8.0, 0.0, -0.01), 'source_shape': (10, 200), 'source_ids': [3]},
        {'subdivision_levels': (3, 2)},
        {'subdivision_levels': (2, 11)},
        {'refinement_rtol': 0.0},
        {'conservation_atol_m2': -1.0},
        {'conservation_rtol': float('inf')},
        {'max_vertices_per_chunk': 10},
    ])
    def test_invalid_input_raises(self, change):
        """Ids outside the lattice, repeated or non-integer ids, rotated or non-finite transforms, bad shapes, non-metre CRS, polar cells, lattices past 180 and bad tolerances all raise ValueError."""
        kwargs = dict(source_ids=[5], source_geotransform=SOURCE_GT, source_shape=SOURCE_SHAPE,
                      target_geotransform=TARGET_GT, target_shape=TARGET_SHAPE, target_crs=TARGET_CRS)
        kwargs.update(change)
        with pytest.raises(ValueError):
            hb.get_overlap_areas_of_lattice_cells_on_grid(**kwargs)

    def test_ledger_keeps_every_id_including_id_zero_and_outside_cells(self, block_result):
        """Id 0 decodes to (0, 0), and ids wholly outside the grid stay in the ledger with all their area outside."""
        ledger = block_result['ledger'].set_index('source_id')
        assert set(ledger.index) == {0, FAR_ID, *BLOCK_IDS.tolist()}
        assert tuple(ledger.loc[0, ['source_row', 'source_col']]) == (0, 0)
        for source_id in (0, FAR_ID):
            assert ledger.loc[source_id, 'assigned_area_m2'] == 0
            assert ledger.loc[source_id, 'outside_grid_area_m2'] == pytest.approx(ledger.loc[source_id, 'source_area_m2'], rel=1e-12)
            assert source_id not in set(block_result['overlaps']['source_id'])

    def test_area_is_conserved_inside_across_and_outside_the_grid(self, block_result):
        """Every residual is within its tolerance, some cells straddle an inner edge and some straddle the grid edge."""
        ledger, overlaps = block_result['ledger'], block_result['overlaps']
        assert (ledger['conservation_residual_m2'].abs() <= ledger['conservation_tolerance_m2']).all()
        assert not overlaps.duplicated(['source_id', 'target_row', 'target_col']).any()
        assert (overlaps.groupby('source_id').size() > 1).any()
        straddling = (ledger['outside_grid_area_m2'] > 0) & (ledger['assigned_area_m2'] > 0)
        assert straddling.any()

    def test_full_tiling_fills_each_target_cell(self, block_result):
        """The block covers the whole grid, so every target cell's overlaps sum to its planar area."""
        totals = block_result['overlaps'].groupby(['target_row', 'target_col'])['overlap_area_m2'].sum()
        assert len(totals) == 25
        np.testing.assert_allclose(totals.to_numpy(), TARGET_CELL ** 2, rtol=1e-9)

    @pytest.mark.parametrize('corrupt', ['perturb_overlap', 'duplicate_key', 'drop_ledger_id', 'exceed_target_cell'])
    def test_conservation_check_rejects_corrupted_tables(self, block_result, corrupt):
        """The production conservation check accepts the returned tables and rejects each kind of corruption."""
        overlaps, ledger = block_result['overlaps'].copy(), block_result['ledger'].copy()
        requested = ledger['source_id'].to_numpy()
        args = (TARGET_CELL ** 2, 1e-9, 1e-3)
        _check_overlap_conservation(overlaps, ledger, requested, *args)
        if corrupt == 'perturb_overlap':
            overlaps.loc[0, 'overlap_area_m2'] += 1.0
        elif corrupt == 'duplicate_key':
            overlaps = pd.concat([overlaps, overlaps.iloc[[0]]], ignore_index=True)
        elif corrupt == 'drop_ledger_id':
            ledger = ledger.iloc[1:]
        else:
            overlaps.loc[0, 'overlap_area_m2'] += TARGET_CELL ** 2
            ledger.loc[ledger['source_id'] == overlaps.loc[0, 'source_id'], 'source_area_m2'] += TARGET_CELL ** 2
        with pytest.raises(ValueError):
            _check_overlap_conservation(overlaps, ledger, requested, *args)

    def test_empty_input_returns_empty_tables_converged(self):
        result = overlap(np.array([], dtype=np.int64))
        assert result['overlaps'].empty and result['ledger'].empty
        assert result['converged'] and result['level'] == 2

    def test_refinement_converges_and_a_single_level_does_not(self):
        """A Ghana-latitude cell converges by the stated rule. One level gives no comparison, so it is not converged."""
        source_id = 6 * 300 + 7
        result = overlap([source_id])
        assert result['converged'] and result['level'] > 2
        assert bool(result['refinement']['passed'].iloc[-1])
        single = overlap([source_id], subdivision_levels=(3, 3))
        assert not single['converged'] and len(single['refinement']) == 1

    def test_result_does_not_depend_on_id_order_or_chunk_size(self, block_result):
        ids = np.concatenate([[0, FAR_ID], BLOCK_IDS])
        shuffled = overlap(np.random.default_rng(0).permutation(ids), max_vertices_per_chunk=4 * 2 ** 8)
        assert shuffled['level'] == block_result['level']
        pd.testing.assert_frame_equal(shuffled['overlaps'], block_result['overlaps'])
        pd.testing.assert_frame_equal(shuffled['ledger'], block_result['ledger'])
