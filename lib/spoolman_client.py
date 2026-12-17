# SPDX-FileCopyrightText: 2024-2025 Sebastian Andersson <sebastian@bittr.nu>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Spoolman client"""

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple
import requests

logger: logging.Logger = logging.getLogger(__name__)

# The first Spoolman version with built-in tag support
# (see https://github.com/Donkie/Spoolman/wiki/Tag-scanners).
TAG_SUPPORT_MIN_VERSION: Tuple[int, int, int] = (0, 27, 0)

# Valid values for the find-spool-by setting
FIND_MODES = ("auto", "tag", "nfc_id", "both")
# Valid values for the store-tag-in setting
STORE_MODES = ("auto", "tag", "nfc_id", "both")


def normalize_uid(identifier: Optional[str]) -> Optional[str]:
    """Convert a tag identifier to Spoolman's tag UID format.

    Spoolman stores UIDs as upper case hex without separators.
    nfcpy formats the bytes without zero padding ("4:a2:b"), so each
    separated part is padded to two digits before they are joined.

    >>> normalize_uid("4:a2:b")
    '04A20B'
    >>> normalize_uid("04:a2:b3:c4")
    '04A2B3C4'
    >>> normalize_uid("04a2b3c4")
    '04A2B3C4'
    >>> normalize_uid("<undefined>") is None
    True
    >>> normalize_uid("") is None
    True
    """
    if not identifier:
        return None
    parts = [part for part in re.split(r"[:\-_ ]", identifier.strip()) if part]
    if not parts:
        return None
    if len(parts) > 1:
        uid = "".join(part.zfill(2) for part in parts)
    else:
        uid = parts[0]
    if not re.fullmatch(r"[0-9a-fA-F]+", uid):
        return None
    return uid.upper()


def parse_version(version: str) -> Optional[Tuple[int, int, int]]:
    """Parse the leading "major.minor.patch" of a version string

    >>> parse_version("0.27.1")
    (0, 27, 1)
    >>> parse_version("v0.28.0-rc1")
    (0, 28, 0)
    >>> parse_version("dev") is None
    True
    """
    match = re.match(r"v?(\d+)\.(\d+)(?:\.(\d+))?", version.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


# pylint: disable=R0903,R0902
class SpoolmanClient:
    """Spoolman Web Client"""

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __init__(
        self,
        url: str,
        find_spool_by: str = "auto",
        store_tag_in: str = "auto",
        report_scans: bool = True,
        reader_id: Optional[str] = None,
        reader_name: Optional[str] = None,
    ) -> None:
        if url.endswith("/"):
            url = url[:-1]
        self.url: str = url

        if find_spool_by not in FIND_MODES:
            logger.warning(
                "Unknown find-spool-by value '%s', using 'auto'", find_spool_by
            )
            find_spool_by = "auto"
        if store_tag_in not in STORE_MODES:
            logger.warning(
                "Unknown store-tag-in value '%s', using 'auto'", store_tag_in
            )
            store_tag_in = "auto"
        self.find_spool_by: str = find_spool_by
        self.store_tag_in: str = store_tag_in
        self.report_scans: bool = report_scans
        self.reader_id: Optional[str] = reader_id
        self.reader_name: Optional[str] = reader_name
        self._tag_support: Optional[bool] = None
        self._warned_no_tag_support: bool = False

    def has_tag_support(self) -> bool:
        """Does Spoolman have built-in tag support (Spoolman >= 0.27.0)?

        The answer is cached once Spoolman has answered. If Spoolman
        can't be reached, False is returned and it is asked again next time.
        """
        if self._tag_support is not None:
            return self._tag_support
        try:
            response = requests.get(self.url + "/api/v1/info", timeout=10)
            if response.status_code != 200:
                logger.warning(
                    "Could not get Spoolman's version: HTTP %d", response.status_code
                )
                return False
            version_str: str = response.json().get("version", "")
        except Exception as ex:  # pylint: disable=W0718
            logger.warning("Could not get Spoolman's version: %s", ex)
            return False

        version = parse_version(version_str)
        if version is None:
            # Unknown version format (dev build?), look for the API instead.
            try:
                response = requests.get(self.url + "/api/v1/tag/reader", timeout=10)
                self._tag_support = response.status_code == 200
            except Exception as ex:  # pylint: disable=W0718
                logger.warning("Could not probe Spoolman's tag API: %s", ex)
                return False
        else:
            self._tag_support = version >= TAG_SUPPORT_MIN_VERSION

        logger.info(
            "Spoolman version %s %s built-in tag support",
            version_str,
            "has" if self._tag_support else "does not have",
        )
        return self._tag_support

    def _use_tags_for_find(self) -> bool:
        if self.find_spool_by == "nfc_id":
            return False
        if not self.has_tag_support():
            if (
                self.find_spool_by in ("tag", "both")
                and not self._warned_no_tag_support
            ):
                self._warned_no_tag_support = True
                logger.warning(
                    "find-spool-by = '%s', but Spoolman has no tag support, "
                    "using the nfc_id field",
                    self.find_spool_by,
                )
            return False
        return True

    def _use_nfc_id_for_find(self, tags_used: bool) -> bool:
        if self.find_spool_by in ("nfc_id", "auto", "both"):
            return True
        return not tags_used

    def _use_tags_for_store(self) -> bool:
        if self.store_tag_in == "nfc_id":
            return False
        if not self.has_tag_support():
            if self.store_tag_in in ("tag", "both") and not self._warned_no_tag_support:
                self._warned_no_tag_support = True
                logger.warning(
                    "store-tag-in = '%s', but Spoolman has no tag support, "
                    "using the nfc_id field",
                    self.store_tag_in,
                )
            return False
        return True

    def _use_nfc_id_for_store(self, tags_used: bool) -> bool:
        if self.store_tag_in in ("nfc_id", "both"):
            return True
        return not tags_used

    def report_tag_scan(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Tell Spoolman a tag was scanned, so its UI can show it.

        Fire and forget: errors are logged and None is returned.
        """
        if not self.report_scans or not self.has_tag_support():
            return None
        uid = normalize_uid(identifier)
        if uid is None:
            return None
        data: Dict[str, Any] = {"uid": uid}
        if self.reader_id:
            data["reader_id"] = self.reader_id
        if self.reader_name:
            data["name"] = self.reader_name
        try:
            response = requests.post(
                self.url + "/api/v1/tag/scan", json=data, timeout=5
            )
            if response.status_code != 200:
                logger.warning(
                    "Spoolman did not accept the tag scan: HTTP %d - %s",
                    response.status_code,
                    response.text,
                )
                return None
            return response.json()
        except Exception as ex:  # pylint: disable=W0718
            logger.warning("Failed to report tag scan to Spoolman: %s", ex)
            return None

    def get_spool_from_tag(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Get the spool the tag is linked to with Spoolman's tag support"""
        uid = normalize_uid(identifier)
        if uid is None:
            return None
        url: str = self.url + "/api/v1/spool"
        response = requests.get(url, params={"tag": uid}, timeout=10)
        if response.status_code != 200:
            raise ValueError(f"Request to spoolman failed: {response}")
        spools: List[Dict[str, Any]] = response.json()
        for spool in spools:
            # Be careful, an older Spoolman would ignore the filter.
            if any(tag.get("uid") == uid for tag in spool.get("tags") or []):
                return spool
        return None

    def find_spool(self, identifier: str) -> Optional[Dict[str, Any]]:
        """Find the spool for the tag, as configured by find-spool-by.

        If the spool was found via the old nfc_id field and tags are
        stored with Spoolman's tag support, the tag is also linked
        to the spool, to migrate it, unless the tag is already linked
        to something else in Spoolman.
        """
        tags_used = self._use_tags_for_find()
        if tags_used:
            spool = self.get_spool_from_tag(identifier)
            if spool:
                logger.debug("Found spool %s via Spoolman's tags", spool["id"])
                return spool

        if self._use_nfc_id_for_find(tags_used):
            spool = self.get_spool_from_nfc_id(identifier)
            if spool:
                logger.debug("Found spool %s via the nfc_id field", spool["id"])
                if self._use_tags_for_store():
                    uid = normalize_uid(identifier)
                    tags = spool.get("tags") or []
                    if uid and not any(tag.get("uid") == uid for tag in tags):
                        logger.info(
                            "Linking tag %s to spool %s in Spoolman", uid, spool["id"]
                        )
                        self.link_tag_to_spool(spool["id"], identifier, move=False)
                return spool

        return None

    def _unlink_tag(self, kind: str, item_id: int, uid: str) -> None:
        url: str = self.url + f"/api/v1/{kind}/{item_id}/tag/{uid}"
        response = requests.delete(url, timeout=10)
        if response.status_code not in (200, 204, 404):
            raise ValueError(f"Request to spoolman failed: {response}: {response.text}")

    def link_tag_to_spool(
        self,
        spool_id: int,
        identifier: str,
        tag_format: Optional[str] = None,
        move: bool = True,
    ) -> bool:
        """Link the tag to the spool with Spoolman's tag support.

        If the tag is linked to something else, it is moved to this spool
        if move is True, otherwise False is returned.
        """
        uid = normalize_uid(identifier)
        if uid is None:
            logger.error("Can't link tag '%s', it is not a valid UID", identifier)
            return False
        url: str = self.url + f"/api/v1/spool/{spool_id}/tag"
        data: Dict[str, Any] = {"uid": uid}
        if tag_format:
            data["format"] = tag_format

        for _ in range(2):
            response = requests.post(url, json=data, timeout=10)
            if response.status_code in (200, 201):
                return True
            if response.status_code != 409:
                raise ValueError(
                    f"Request to spoolman failed: {response}: {response.text}"
                )
            conflict: Dict[str, Any] = response.json()
            if conflict.get("spool_id") == spool_id:
                # Already linked to the right spool
                return True
            if not move:
                logger.info(
                    "Tag %s is already linked to %s in Spoolman, not moving it",
                    uid,
                    (
                        f"spool {conflict['spool_id']}"
                        if conflict.get("spool_id") is not None
                        else f"filament {conflict.get('filament_id')}"
                    ),
                )
                return False
            if conflict.get("spool_id") is not None:
                logger.info(
                    "Moving tag %s from spool %s", uid, conflict.get("spool_id")
                )
                self._unlink_tag("spool", conflict["spool_id"], uid)
            elif conflict.get("filament_id") is not None:
                logger.info(
                    "Moving tag %s from filament %s", uid, conflict.get("filament_id")
                )
                self._unlink_tag("filament", conflict["filament_id"], uid)
            else:
                raise ValueError(f"Request to spoolman failed: {response.text}")

        raise ValueError(f"Could not link tag {uid} to spool {spool_id}")

    def store_tag_for_spool(
        self, spool_id: int, identifier: str, tag_format: Optional[str] = None
    ) -> bool:
        """Connect the tag to the spool, as configured by store-tag-in"""
        tags_used = self._use_tags_for_store()
        if tags_used:
            if not self.link_tag_to_spool(spool_id, identifier, tag_format):
                return False
        if self._use_nfc_id_for_store(tags_used):
            if not self.set_nfc_id_for_spool(spool_id, identifier):
                return False
        return True

    def get_spool(self, spool_id: int) -> Dict[str, Any]:
        """Get the spool from Spoolman"""
        url: str = self.url + f"/api/v1/spool/{spool_id}"
        response = requests.get(url, timeout=10)
        if response.status_code != 200:
            raise ValueError(f"Request to spoolman failed: {response}")
        return response.json()

    def get_spools(self) -> List[Dict[str, Any]]:
        """Get the spools from spoolman"""
        url: str = self.url + "/api/v1/spool"
        response = requests.get(url, timeout=10)
        if response.status_code != 200:
            raise ValueError(f"Request to spoolman failed: {response}")
        records: List[Dict[str, Any]] = json.loads(response.text)
        return records

    def get_spool_from_nfc_id(self, nfc_id: str) -> Optional[Dict[str, Any]]:
        """Get the spool with the given nfc_id"""
        nfc_id = f'"{nfc_id.lower()}"'
        spools: List[Dict[str, Any]] = self.get_spools()
        for spool in spools:
            if "extra" in spool:
                stored_id: Optional[str] = spool["extra"].get("nfc_id")
                if stored_id:
                    stored_id = stored_id.lower()
                if stored_id == nfc_id:
                    return spool

        return None

    def clear_nfc_id_for_spool(self, spool_id: int) -> None:
        """Clear the nfc_id field for the given spool"""
        spool: Dict[str, Any] = self.get_spool(spool_id)

        extra: Optional[Dict[str, Any]] = spool.get("extra")
        if not extra:
            extra = {}
        extra["nfc_id"] = '""'

        url: str = self.url + f"/api/v1/spool/{spool_id}"
        response = requests.patch(url, timeout=10, json={"extra": extra})
        if response.status_code != 200:
            raise ValueError(f"Request to spoolman failed: {response}: {response.text}")

    def set_nfc_id_for_spool(self, spool_id: int, nfc_id: str) -> bool:
        """Set the nfc_id field on the given spool, clear on others"""
        spool: Optional[Dict[str, Any]] = self.get_spool_from_nfc_id(nfc_id)

        if spool and spool["id"] == spool_id:
            # Already set on the right spool
            return True

        if spool:
            self.clear_nfc_id_for_spool(spool["id"])

        nfc_id = f'"{nfc_id.lower()}"'
        spool_dict: Dict[str, Any] = self.get_spool(spool_id)

        extra: Optional[Dict[str, Any]] = spool_dict.get("extra")
        if not extra:
            extra = {}
        extra["nfc_id"] = nfc_id

        url: str = self.url + f"/api/v1/spool/{spool_id}"
        response = requests.patch(url, timeout=10, json={"extra": extra})
        if response.status_code != 200:
            raise ValueError(f"Request to spoolman failed: {response}: {response.text}")

        return True

    def find_vendor_by_name(self, name: str) -> Optional[int]:
        """Find a vendor by name

        Args:
            name: Vendor name to search for

        Returns:
            Vendor ID if found, None otherwise
        """
        try:
            url: str = self.url + "/api/v1/vendor"
            response = requests.get(url, timeout=10)
            if response.status_code != 200:
                logger.error(
                    "Failed to find vendor '%s': HTTP %d - %s",
                    name,
                    response.status_code,
                    response.text,
                )
                return None

            vendors = response.json()

            # Search for matching vendor (case-insensitive)
            for vendor in vendors:
                if vendor.get("name", "").lower() == name.lower():
                    return vendor["id"]

            return None
        except Exception as ex:  # pylint: disable=W0718
            logger.error("Exception while finding vendor '%s': %s", name, ex)
            return None

    def create_vendor(
        self, name: str, empty_spool_weight: Optional[float]
    ) -> Optional[int]:
        """Create a new vendor

        Args:
            name: Vendor name

        Returns:
            Vendor ID if created successfully, None otherwise
        """
        try:
            url: str = self.url + "/api/v1/vendor"
            data = {"name": name}
            if empty_spool_weight:
                data["empty_spool_weight"] = str(empty_spool_weight)
            response = requests.post(url, json=data, timeout=10)
            if response.status_code not in (200, 201):
                logger.error(
                    "Failed to create vendor '%s': HTTP %d - %s",
                    name,
                    response.status_code,
                    response.text,
                )
                return None

            vendor = response.json()
            return vendor.get("id")
        except Exception as ex:  # pylint: disable=W0718
            logger.error("Exception while creating vendor '%s': %s", name, ex)
            return None

    def find_filament_by_vendor_and_name(
        self, vendor_id: int, name: str
    ) -> Optional[int]:
        """Find a filament by vendor ID and name

        Args:
            vendor_id: Vendor ID
            name: Filament name

        Returns:
            Filament ID if found, None otherwise
        """
        try:
            url: str = self.url + "/api/v1/filament"
            params = {"vendor_id": vendor_id}
            response = requests.get(url, params=params, timeout=10)
            if response.status_code != 200:
                logger.error(
                    "Failed to find filament '%s' for vendor %d: HTTP %d - %s",
                    name,
                    vendor_id,
                    response.status_code,
                    response.text,
                )
                return None

            filaments = response.json()

            # Search for matching filament (case-insensitive)
            for filament in filaments:
                if filament.get("name", "").lower() == name.lower():
                    return filament["id"]

            return None
        except Exception as ex:  # pylint: disable=W0718
            logger.error(
                "Exception while finding filament '%s' for vendor %d: %s",
                name,
                vendor_id,
                ex,
            )
            return None

    def find_filament_by_vendor_material_and_name(
        self, vendor_id: int, material: str, name: str
    ) -> Optional[int]:
        """Find a filament by vendor ID, material, and name

        Args:
            vendor_id: Vendor ID
            material: Filament material (e.g., "PLA", "PETG-CF")
            name: Filament name

        Returns:
            Filament ID if found, None otherwise
        """
        try:
            url: str = self.url + "/api/v1/filament"
            params = {"vendor_id": vendor_id}
            response = requests.get(url, params=params, timeout=10)
            if response.status_code != 200:
                logger.error(
                    "Failed to find filament '%s' (material: %s) for vendor %d: HTTP %d - %s",
                    name,
                    material,
                    vendor_id,
                    response.status_code,
                    response.text,
                )
                return None

            filaments = response.json()

            # Search for matching filament (case-insensitive) by material AND name
            for filament in filaments:
                if (
                    filament.get("name", "").lower() == name.lower()
                    and filament.get("material", "").lower() == material.lower()
                ):
                    return filament["id"]

            return None
        except Exception as ex:  # pylint: disable=W0718
            logger.error(
                "Exception while finding filament '%s' (material: %s) for vendor %d: %s",
                name,
                material,
                vendor_id,
                ex,
            )
            return None

    def create_filament(
        self,
        data: Dict[str, Any],
    ) -> Optional[int]:
        """Create a new filament

        Args:
            data: Dictionary containing filament data fields to send to Spoolman API
                  Required: vendor_id, name, material, density, diameter, color_hex
                  Optional: weight, settings_bed_temp, settings_extruder_temp,
                           multi_color_hexes, extra, etc.

        Returns:
            Filament ID if created successfully, None otherwise
        """
        try:
            url: str = self.url + "/api/v1/filament"
            logger.debug("Creating new filament: %s", data)
            response = requests.post(url, json=data, timeout=10)
            if response.status_code not in (200, 201):
                logger.error(
                    "Failed to create filament: HTTP %d - %s",
                    response.status_code,
                    response.text,
                )
                return None

            filament = response.json()
            return filament.get("id")
        except Exception as ex:  # pylint: disable=W0718
            logger.error("Exception while creating filament: %s", ex)
            return None

    def create_spool(
        self,
        data: Dict[str, Any],
        identifier: Optional[str] = None,
        tag_format: Optional[str] = None,
    ) -> Optional[int]:
        """Create a new spool

        Args:
            data: Dictionary containing spool data fields to send to Spoolman API
                  Required: filament_id
                  Optional: remaining_weight, lot_nr, extra, etc.
            identifier: The tag's identifier, stored as configured by store-tag-in
            tag_format: The tag's format, like "openprinttag"

        Returns:
            Spool ID if created successfully, None otherwise
        """
        try:
            tags_used = False
            if identifier:
                tags_used = self._use_tags_for_store()
                if self._use_nfc_id_for_store(tags_used):
                    data.setdefault("extra", {})
                    data["extra"]["nfc_id"] = f'"{identifier.lower()}"'
            url: str = self.url + "/api/v1/spool"
            logger.debug("Creating new spool: %s", data)
            response = requests.post(url, json=data, timeout=10)
            if response.status_code not in (200, 201):
                logger.error(
                    "Failed to create spool: HTTP %d - %s",
                    response.status_code,
                    response.text,
                )
                return None

            spool = response.json()
            spool_id: Optional[int] = spool.get("id")
            if spool_id is not None and identifier and tags_used:
                self.link_tag_to_spool(spool_id, identifier, tag_format)
            return spool_id
        except Exception as ex:  # pylint: disable=W0718
            logger.error("Exception while creating spool: %s", ex)
            return None
