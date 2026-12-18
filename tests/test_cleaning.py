"""Unit tests for legacy-value cleaning, using real values from the OpenRefine data."""

from decimal import Decimal

import pytest

from collection import cleaning as c


def approx(d, x, tol=0.0001):
    return abs(float(d) - x) < tol


class TestCoordinates:
    def test_tahiti_packed_dms_gets_south_west(self):
        r = c.parse_coordinates("172010", "1492510", "French Polynesia")
        assert approx(r.latitude, -(17 + 20 / 60 + 10 / 3600))
        assert approx(r.longitude, -(149 + 25 / 60 + 10 / 3600))
        assert r.verbatim == "172010, 1492510"
        assert not r.needs_review

    def test_costa_rica_packed_dms_north_west(self):
        r = c.parse_coordinates("102215", "840512", "Costa Rica")
        assert approx(r.latitude, 10 + 22 / 60 + 15 / 3600)
        assert approx(r.longitude, -(84 + 5 / 60 + 12 / 3600))
        assert not r.needs_review

    def test_missing_zero_in_minutes_is_repaired_and_flagged(self):
        # 10945 read plainly is 1°09'45" (outside Costa Rica); 10°09'45" is meant.
        r = c.parse_coordinates("10945", "841122", "Costa Rica")
        assert approx(r.latitude, 10 + 9 / 60 + 45 / 3600)
        assert r.needs_review
        assert "missing zero" in r.notes[0]

    def test_invalid_seconds_repaired(self):
        # 83271: '71' seconds is impossible; 83°27'01" fits Costa Rica.
        r = c.parse_coordinates("85230", "83271", "Costa Rica")
        assert approx(r.latitude, 8 + 52 / 60 + 30 / 3600)
        assert approx(r.longitude, -83.45, tol=0.01)
        assert r.needs_review

    def test_decimal_is_kept(self):
        r = c.parse_coordinates("35.12345678901234", "138.98765432109876", "Japan")
        assert r.latitude == Decimal("35.123457")
        assert r.longitude == Decimal("138.987654")
        assert r.verbatim == ""
        assert not r.needs_review

    def test_decimal_outside_country_flagged(self):
        r = c.parse_coordinates("-35.6", "139.2", "Japan")
        assert r.needs_review

    def test_packed_without_known_country_flagged_and_blank(self):
        r = c.parse_coordinates("172010", "1492510", "")
        assert r.latitude is None and r.needs_review

    def test_blank(self):
        r = c.parse_coordinates("", "", "Japan")
        assert r.latitude is None and not r.needs_review and r.verbatim == ""

    def test_text_flagged(self):
        r = c.parse_coordinates("17 32 25 S", "149 49 36 W", "French Polynesia")
        assert r.latitude is None and r.needs_review


class TestDates:
    def test_java_date_matching_columns_dropped(self):
        assert c.parse_partial_date("1989", "8", "3", "Thu Aug 03 00:00:00 EDT 1989") == (1989, 8, 3, "", "")

    def test_iso_verbatim_matching(self):
        assert c.parse_partial_date("2012", "6", "25", "2012-06-25")[:4] == (2012, 6, 25, "")

    def test_mismatch_kept_and_noted(self):
        y, m, d, v, note = c.parse_partial_date("1990", "8", "3", "Thu Aug 03 00:00:00 EDT 1989")
        assert (y, m, d) == (1990, 8, 3) and v and "differs" in note

    def test_partial(self):
        assert c.parse_partial_date("1998", "", "", "")[:3] == (1998, None, None)

    def test_free_text_verbatim_kept(self):
        assert c.parse_partial_date("", "", "", "spring 1950")[3] == "spring 1950"

    def test_from_verbatim_when_columns_blank(self):
        assert c.parse_partial_date("", "", "", "Wed Feb 04 00:00:00 EST 1998")[:3] == (1998, 2, 4)


class TestOther:
    @pytest.mark.parametrize("raw,expected", [("20", 20), ("19 ft", 6), ("30 ft", 9), ("", None)])
    def test_elevation_uncertainty(self, raw, expected):
        assert c.parse_elevation_uncertainty(raw)[0] == expected

    @pytest.mark.parametrize("raw,expected", [
        ("U.S.A.", "United States"), ("USA", "United States"), ("Rarotonga", "Cook Islands"),
        ("French Polynesia", "French Polynesia"), ("", ""),
    ])
    def test_country(self, raw, expected):
        assert c.normalize_country(raw)[0] == expected

    def test_country_island_moved(self):
        assert c.normalize_country("Rarotonga")[1] == "Rarotonga"

    @pytest.mark.parametrize("raw,expected", [("var", "var."), ("variety", "var."), ("fo.", "f."), ("", "")])
    def test_rank(self, raw, expected):
        assert c.normalize_rank(raw) == expected

    @pytest.mark.parametrize("raw,expected", [("cf", "cf."), ("aff", "aff."), ("", "")])
    def test_qualifier(self, raw, expected):
        assert c.normalize_qualifier(raw) == expected

    @pytest.mark.parametrize("raw,expected", [("S.N.", "s.n."), ("s.n.", "s.n."), ("94/059", "94/059")])
    def test_record_number(self, raw, expected):
        assert c.normalize_record_number(raw) == expected

    def test_parse_int(self):
        assert c.parse_int("12.0") == 12 and c.parse_int("x") is None and c.parse_int("") is None


@pytest.mark.parametrize("raw,expected", [
    ("sp", ("", "")), ("sp.", ("", "")), ("sp1", ("", "sp1")), ("sp. A", ("", "sp. A")),
    ("spp.", ("", "")), ("repens", ("repens", "")), ("sphenoides", ("sphenoides", "")),
    ("speciosa", ("speciosa", "")),
])
def test_placeholder_epithet(raw, expected):
    assert c.split_placeholder_epithet(raw) == expected


class TestRedeterminations:
    def names(self, edits, current):
        return [d["name"] for d in c.parse_redeterminations(edits, current)]

    def test_genus_change(self):
        out = c.parse_redeterminations("10/25/17: Changed genus from Acrophorus to Dryopteris", "Dryopteris nodosa")
        assert out[0]["name"] == "Acrophorus nodosa" and out[0]["superseded_on"] == "2017-10-25"

    def test_abbreviated_genus(self):
        assert self.names("11/4/16: changed from A. macraei to A. aethiopicum", "Asplenium aethiopicum") == [
            "Asplenium macraei"]

    def test_epithet_only(self):
        edits = "2018-02-20: change from hymenophylloides to diaphanum.\n\nFollowing new treatment of Ponce"
        assert self.names(edits, "Polyphlebium diaphanum") == ["Polyphlebium hymenophylloides"]

    def test_reverse_order_phrase(self):
        edits = "2019-11-11: change to galeottii from trichopodium per Dr. Example's email 2019-04-29"
        assert self.names(edits, "Trichomanes galeottii") == ["Trichomanes trichopodium"]

    def test_chain_in_date_order(self):
        edits = ("2017-05-29: change from M. atrogriseum to M. sp2\n"
                 "2019-09-03: change species to glabrum from sp2 per Dr. Example's email 2018-05-07")
        out = c.parse_redeterminations(edits, "Megalastrum glabrum")
        assert [d["name"] for d in out] == ["Megalastrum atrogriseum", "Megalastrum sp2"]
        assert out[1]["identified_on"] == "2017-05-29" and out[1]["superseded_on"] == "2019-09-03"

    def test_authors_dropped(self):
        edits = ("9/24/16: change from Pachypleuria vestita (Blume) C. Presl to Humata repens (L.f.) Diels "
                 "based on Dr. Example's email.")
        assert self.names(edits, "Davallia repens") == ["Pachypleuria vestita"]

    def test_taxonomy_update_is_a_name_change(self):
        out = c.parse_redeterminations(
            "2016-12-30: updated taxonomy (changed genus from Thelypteris to Amauropelta)", "Amauropelta rudis")
        assert out[0]["name"] == "Thelypteris rudis" and out[0]["kind"] == "name change"

    def test_vel_aff_dropped(self):
        assert self.names("11/4/16: changed from P. marquesicum vel aff to Plesioneuron sp1",
                          "Plesioneuron sp1") == ["Plesioneuron marquesicum"]

    def test_quoted_morphospecies(self):
        out = c.parse_redeterminations('12/6/2015 changed from "ribbon, no gemmae" to "large cordate"', "Hymenophyllum")
        assert out[0]["name"] == "" and out[0]["morphospecies"] == "ribbon no gemmae"
        assert out[0]["kind"] == "morphospecies change"

    def test_nothing_to_parse(self):
        assert self.names("2016-12-9 new synonym", "Parablechnum pacificum") == []
        assert self.names("delete original latitude '8057600'", "X y") == []


@pytest.mark.parametrize("raw,expected", [
    ("minutum2", ("minutum", "minutum2")), ("asaegrayi1", ("asaegrayi", "asaegrayi1")),
    ("sp1", ("sp1", "")), ("minutum", ("minutum", "")),
])
def test_morpho_epithet(raw, expected):
    assert c.split_morpho_epithet(raw) == expected
