import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import poll


class PollTests(unittest.TestCase):
    def setUp(self):
        poll.MOBILE_DEVICE_KEYS.clear()

    def test_verify_results(self):
        self.assertEqual(poll.classify_verify("false"), "code")
        self.assertEqual(poll.classify_verify('"false"'), "code")
        self.assertEqual(poll.classify_verify("Account doesn't exist!"), "signin")
        self.assertEqual(poll.classify_verify("true"), "password")

    def test_op_errors_stay_coarse(self):
        self.assertEqual(poll.op_reason("connecting to desktop app"), "locked")
        self.assertEqual(poll.op_reason("isn't an item in the vault"), "item")
        self.assertEqual(poll.op_reason("something else"), "signin")

    def test_page_inputs_and_foreign_links(self):
        page = """
        <form>
          <input name="__RequestVerificationToken" value="token-value" />
          <input id="UplistConfigId" value="42" />
          <a href="/Dv/Index">Board</a>
          <a href="https://example.invalid/steal">No</a>
        </form>
        """
        parsed = poll.parse_page(page)
        self.assertEqual(parsed.inputs["__RequestVerificationToken"], "token-value")
        self.assertEqual(poll.board_params(page)["upListConfigId"], "42")
        self.assertEqual(poll.same_origin_path("https://example.invalid/steal"), "")
        self.assertEqual(poll.same_origin_path("/Dv/Index"), "/Dv/Index")

    def test_state_file_keeps_names_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            os.environ["NEXTUP_UP_STATE"] = path
            try:
                poll.save_state(True, [{
                    "name": "Alex Kim",
                    "time": "11:40am",
                    "point": True,
                    "password": "secret-value",
                }], "ok")
                saved = Path(path).read_text()
            finally:
                os.environ.pop("NEXTUP_UP_STATE", None)
        self.assertNotIn("secret-value", saved)
        data = json.loads(saved)
        self.assertEqual(list(data["rows"][0]), ["name", "time", "point"])

    def test_position_order_drops_the_activity_column(self):
        payload = json.dumps([{
            "PositionList": [{
                "FriendlyName": "Alex Kim",
                "StatusId": 1,
                "LeapFrogTypeId": 0,
                "StatusDateLocal": "2026-11-19T13:20:59",
                "RotationTime": "2026-11-19T15:01:18.5124752",
            }, {
                "FriendlyName": "Casey Diaz",
                "StatusId": 1,
                "LeapFrogTypeId": 0,
                "RotationTime": "2026-11-19T16:00:00",
            }],
            "ActivityList": [{"FriendlyName": "Blair Chen", "GuestFirstName": "Pat"}],
        }])
        rows = poll.order_rows(payload, "2", "0")
        packed = json.dumps(rows)
        self.assertEqual(rows[0]["name"], "Alex Kim")
        self.assertEqual([row["time"] for row in rows], ["15:01", ""])
        self.assertNotIn("13:20", packed)
        self.assertNotIn("Blair", packed)
        self.assertIn("Casey Diaz", packed)
        self.assertNotIn("Pat", packed)

    def test_board_context_permissions_and_device_key_override(self):
        base = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="2" />
        <input id="DeviceKey" value="DESK_KEY" />
        """
        self_only = (
            base
            + '<input id="IsAddSelfActive" value="True" /><input id="txbIsUserAddSelf" value="True" />'
            + '<input id="IsRemoveSelfActive" value="True" /><input id="txbIsUserRemoveSelf" value="True" />'
        )
        ctx = poll.board_context(self_only)
        self.assertTrue(ctx["canJoin"])
        self.assertTrue(ctx["canLeave"])
        self.assertEqual(ctx["deviceKey"], "DESK_KEY")
        self.assertEqual(ctx["ruleDeviceTypeId"], "")

        disallowed = base + '<input id="IsAddSelfActive" value="False" /><input id="txbIsUserAddSelf" value="True" />'
        self.assertFalse(poll.board_context(disallowed)["canJoin"])

        ext_override = self_only + '<input id="txbAddDeviceKey" value="EXT_DESK_KEY" />'
        ext_ctx = poll.board_context(ext_override)
        self.assertEqual(ext_ctx["deviceKey"], "EXT_DESK_KEY")
        self.assertEqual(ext_ctx["ruleDeviceTypeId"], "2")

        self.assertTrue(poll.board_context(base)["canJoin"])

    def test_position_meta_detects_joined_and_leapfrog(self):
        payload = json.dumps([{
            "PositionList": [
                {"PersonId": 10, "FriendlyName": "Alex Kim", "StatusId": 41, "LeapFrogTypeId": 1},
                {"PersonId": 99, "FriendlyName": "Giao Nguyen", "StatusId": 12, "LeapFrogTypeId": 0},
                {"PersonId": 20, "FriendlyName": "Blair Chen", "StatusId": 41, "LeapFrogTypeId": 0},
            ]
        }])
        meta = poll.position_meta(payload, auth_user_id="99", shift_type_id="0")
        self.assertFalse(meta["joined"])
        self.assertTrue(meta["isLeapFrogPresent"])
        self.assertEqual(meta["upListRepCount"], 2)

        meta_on = poll.position_meta(payload, auth_user_id="20", shift_type_id="0")
        self.assertTrue(meta_on["joined"])

    def test_build_add_rep_payload_and_parse_result(self):
        ctx = {
            "upListConfigId": "42",
            "personId": "99",
            "authName": "Giao Nguyen",
            "timeOffset": "-5",
            "locationId": "7",
            "serviceTypeCategoryId": "1",
            "deviceTypeId": "2",
            "advFinTypeId": "0",
            "locGroupId": "3",
            "isBeta": "False",
            "isFinancePause": "false",
            "isJumpList": "false",
            "isGuestWaitQueue": "true",
            "isPaga": "false",
            "deviceKey": "DESK_KEY",
            "ruleDeviceTypeId": "2",
        }
        payload = poll.build_add_rep_payload(ctx, up_list_rep_count=3, is_leap_frog_present=True)
        self.assertEqual(payload["personId"], "99")
        self.assertEqual(payload["upListConfigId"], "42")
        self.assertEqual(payload["upListRepCount"], "3")
        self.assertEqual(payload["isLeapFrogPresent"], "true")
        self.assertEqual(payload["deviceKey"], "DESK_KEY")
        self.assertEqual(payload["ruleDeviceTypeId"], "2")
        self.assertEqual(payload["rowVer"], "")

        self.assertEqual(poll.parse_add_rep_result('{"Result":true,"Message":""}'), (True, ""))
        self.assertEqual(
            poll.parse_add_rep_result('{"Result":false,"Message":"Adding yourself is turned off."}'),
            (False, "Adding yourself is turned off."),
        )
        self.assertEqual(
            poll.parse_add_rep_result('{"Result":false,"Message":"<b>bad</b>"}'),
            (False, ""),
        )

    def test_join_board_posts_add_rep_and_respects_holds_and_already_joined(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Giao Nguyen" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="2" />
        <input id="DeviceKey" value="DESK_KEY" />
        <input id="IsAddSelfActive" value="True" />
        <input id="txbIsUserAddSelf" value="True" />
        """
        open_list = json.dumps([{
            "PositionList": [
                {"PersonId": 10, "FriendlyName": "Alex Kim", "StatusId": 41, "LeapFrogTypeId": 0}
            ]
        }])
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False, "IsCrmLock": False, "IsFinanceLock": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                self.assertIn("upListHistoryId=0", url)
                return url, 200, "[]"
            if "/Dv/GetRepActiveHistory" in url:
                self.assertIn("upListHistoryId=0", url)
                return url, 200, "null"
            if url.endswith("/Dv/AddRep"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"Result": True, "Message": ""})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.join_board(object())
        self.assertEqual(result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["personId"], "99")
        self.assertEqual(posted[0]["upListConfigId"], "42")
        self.assertEqual(posted[0]["upListRepCount"], "1")
        self.assertEqual(posted[0]["deviceKey"], "DESK_KEY")

        def hold_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": True, "IsCrmLock": False, "IsFinanceLock": False})
            raise AssertionError("Should not post AddRep when on hold: " + url)

        with mock.patch.object(poll, "request", side_effect=hold_request):
            hold_result = poll.join_board(object())
        self.assertFalse(hold_result["ok"])
        self.assertEqual(hold_result["status"], "hold")

        already_list = json.dumps([{
            "PositionList": [
                {"PersonId": 99, "FriendlyName": "Giao Nguyen", "StatusId": 41, "LeapFrogTypeId": 0}
            ]
        }])

        def already_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, already_list
            raise AssertionError("Should not check holds or post AddRep when already joined: " + url)

        with mock.patch.object(poll, "request", side_effect=already_request):
            already_result = poll.join_board(object())
        self.assertEqual(already_result, {"ok": True, "status": "already", "message": ""})

    def test_join_answers_one_open_record_and_leaves_a_choice(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Giao Nguyen" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="IsAddSelfActive" value="True" />
        <input id="txbIsUserAddSelf" value="True" />
        """
        open_list = json.dumps([{"PositionList": [{"PersonId": 10, "FriendlyName": "Alex Kim", "StatusId": 41}]}])
        record = {
            "PersonId": 99,
            "StatusId": 11,
            "StatusName": "Walk-In",
            "UpListId": 42,
            "UpListIdentity": 8,
            "UpListHistoryId": 555,
            "RowVerString": "row-open",
            "StatusDateLocal": "12/12/2026 9:00:00 AM",
            "TurnFromId": 0,
        }
        tree = [{
            "ReturnButtons": [{
                "StatusTypeId": 3,
                "IsGraceBottom": False,
                "RemoveStatusIdArray": "11",
                "IsAutoReturn": 1,
                "StatusId": 31,
                "StatusName": "No Opp",
            }],
            "RemoveButtons": [{"StatusId": 11, "ReturnStatusId": 31, "OpportunityTypeId": 0}],
        }]
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, "[]"
            if "/Dv/GetRepActiveHistory" in url:
                return url, 200, json.dumps(record)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps(tree)
            if url.endswith("/Dv/UpListReturn"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.join_board(object())
        self.assertEqual(result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(posted[0]["personId"], "99")
        self.assertEqual(posted[0]["statusId"], "11")
        self.assertEqual(posted[0]["convertStatusId"], "31")
        self.assertEqual(posted[0]["convertsName"], "No Opp")
        self.assertEqual(posted[0]["upListHistoryId"], "555")
        self.assertEqual(posted[0]["rowVer"], "row-open")
        self.assertEqual(posted[0]["convertToAnotherId"], "41")

        choices = [{
            "ReturnButtons": [
                {"StatusTypeId": 3, "RemoveStatusIdArray": "11", "IsAutoReturn": 0, "StatusId": 31, "StatusName": "No Opp"},
                {"StatusTypeId": 3, "RemoveStatusIdArray": "11", "IsAutoReturn": 0, "StatusId": 32, "StatusName": "Sold"},
            ],
            "RemoveButtons": [],
        }]

        def choice_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, "[]"
            if "/Dv/GetRepActiveHistory" in url:
                return url, 200, json.dumps(record)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps(choices)
            raise AssertionError("Should not post a return when the record still needs an answer: " + url)

        with mock.patch.object(poll, "request", side_effect=choice_request):
            choice = poll.join_board(object())
        self.assertFalse(choice["ok"])
        self.assertEqual(choice["status"], "refused")
        self.assertIn("Walk-In", choice["message"])

        appt = dict(record)
        appt["StatusId"] = 12
        appt["StatusName"] = "Appt/BeBack"
        appt_tree = [{
            "ReturnButtons": [
                {
                    "StatusTypeId": 3,
                    "DisplayOrder": 2,
                    "RemoveStatusIdArray": "12",
                    "IsAutoReturn": 0,
                    "IsVisitType": True,
                    "StatusId": 23,
                    "StatusName": "Be Back",
                },
                {
                    "StatusTypeId": 3,
                    "DisplayOrder": 1,
                    "RemoveStatusIdArray": "12",
                    "IsAutoReturn": 0,
                    "IsVisitType": True,
                    "StatusId": 12,
                    "StatusName": "Appt/BeBack",
                },
            ],
            "RemoveButtons": [{"StatusId": 12, "ReturnStatusId": 12, "OpportunityTypeId": 1}],
        }]
        appt_posted = []

        def appt_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([appt])
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps(appt_tree)
            if url.endswith("/Dv/UpListReturn"):
                appt_posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=appt_request):
            appt_result = poll.join_board(object())
        self.assertEqual(appt_result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(appt_posted[0]["statusId"], "12")
        self.assertEqual(appt_posted[0]["convertStatusId"], "12")
        self.assertEqual(appt_posted[0]["convertsName"], "Appt/BeBack")
        self.assertEqual(appt_posted[0]["opportunityTypeId"], "1")
        self.assertEqual(appt_posted[0]["upListHistoryId"], "555")
        self.assertEqual(appt_posted[0]["upListIdentity"], "8")
        self.assertEqual(appt_posted[0]["rowVer"], "row-open")
        self.assertEqual(appt_posted[0]["dynQ1"], "")
        self.assertEqual(appt_posted[0]["yesNoArray"], "")

    def test_join_checks_in_an_appointment_on_the_activity_list(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Giao Nguyen" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="IsAddSelfActive" value="True" />
        <input id="txbIsUserAddSelf" value="True" />
        """
        board = json.dumps([{
            "PositionList": [{"PersonId": 10, "FriendlyName": "Alex Kim", "StatusId": 41}],
            "ActivityList": [{
                "PersonId": 99,
                "FriendlyName": "Giao Nguyen",
                "StatusId": 12,
                "StatusValue": "Appt/BeBack",
                "UpListHistoryId": 777,
                "ActRowVerString": "act-row",
                "UpListId": 42,
                "ServiceTypeCategoryId": 2,
                "IsBookMark": True,
            }],
        }])
        history = {
            "PersonId": 99,
            "StatusId": 12,
            "StatusName": "Appt/BeBack",
            "UpListHistoryId": 777,
            "UpListIdentity": 15,
            "UpListId": 42,
            "RowVerString": "hist-row",
            "ServiceTypeCategoryId": 2,
        }
        posted = []
        history_urls = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                history_urls.append(url)
                self.assertIn("upListHistoryId=0", url)
                return url, 200, json.dumps([history])
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.join_board(object())
        self.assertEqual(result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(len(history_urls), 1)
        self.assertEqual(posted[0]["statusId"], "12")
        self.assertEqual(posted[0]["convertStatusId"], "12")
        self.assertEqual(posted[0]["upListHistoryId"], "777")
        self.assertEqual(posted[0]["upListIdentity"], "15")
        self.assertEqual(posted[0]["upListId"], "42")
        self.assertEqual(posted[0]["rowVer"], "hist-row")
        self.assertEqual(posted[0]["serviceTypeCategoryId"], "1")
        self.assertEqual(posted[0]["dynQ1"], "")
        self.assertEqual(posted[0]["yesNoArray"], "")
        self.assertNotIn("act-row", posted[0]["rowVer"])

        specific_posted = []

        def specific_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                if "upListHistoryId=0" in url:
                    return url, 200, "[]"
                self.assertIn("upListHistoryId=777", url)
                return url, 200, json.dumps([history])
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                specific_posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=specific_request):
            specific = poll.join_board(object())
        self.assertEqual(specific, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(specific_posted[0]["upListIdentity"], "15")
        self.assertEqual(specific_posted[0]["rowVer"], "hist-row")

        fallback_posted = []

        def fallback_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 500, "Something went wrong (HTTP 500). Reference 3590C67"
            if "/Dv/GetRepActiveHistory" in url:
                self.assertIn("upListHistoryId=0", url)
                return url, 200, json.dumps({
                    "PersonId": 99,
                    "StatusId": 12,
                    "StatusName": "Appt/BeBack",
                    "UpListHistoryId": 777,
                    "UpListIdentity": 18,
                    "UpListId": 42,
                    "RowVerString": "active-row",
                })
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                fallback_posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fallback_request):
            fallback = poll.join_board(object())
        self.assertEqual(fallback, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(fallback_posted[0]["upListHistoryId"], "0")
        self.assertEqual(fallback_posted[0]["upListIdentity"], "18")
        self.assertEqual(fallback_posted[0]["rowVer"], "active-row")

    def test_join_reads_identity_when_the_history_row_has_none(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Giao Nguyen" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="IsAddSelfActive" value="True" />
        <input id="txbIsUserAddSelf" value="True" />
        """
        board = json.dumps([{
            "PositionList": [{"PersonId": 10, "FriendlyName": "Robert Polanco", "StatusId": 41, "RotationTime": "17:35"}],
            "ActivityList": [{
                "PersonId": 99,
                "FriendlyName": "Giao Nguyen",
                "StatusId": 12,
                "StatusValue": "Appt/BeBack",
                "UpListHistoryId": 131943682,
                "ActRowVerString": "act-row",
                "UpListId": 42,
                "IsBookMark": True,
            }],
        }])
        history = {
            "PersonId": 99,
            "StatusId": 12,
            "StatusName": "Appt/BeBack",
            "UpListHistoryId": 131943682,
            "UpListIdentity": 0,
            "UpListId": 42,
            "RowVerString": "hist-row",
        }
        active = dict(history)
        active["UpListIdentity"] = 18
        posted = []
        active_urls = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([history])
            if "/Dv/GetRepActiveHistory" in url:
                active_urls.append(url)
                return url, 200, json.dumps(active)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.join_board(object())
        self.assertEqual(result, {"ok": True, "status": "joined", "message": ""})
        self.assertTrue(any("upListHistoryId=0" in url for url in active_urls))
        self.assertEqual(posted[0]["upListHistoryId"], "0")
        self.assertEqual(posted[0]["upListIdentity"], "18")
        self.assertEqual(posted[0]["rowVer"], "hist-row")
        self.assertEqual(posted[0]["turnFromId"], "0")
        self.assertEqual(posted[0]["turnToId"], "0")
        self.assertEqual(posted[0]["yesNoArray"], "")

        other = dict(active)
        other["UpListHistoryId"] = 555001
        other["UpListIdentity"] = 86832381
        other["RowVerString"] = "active-row"
        other_posted = []

        def other_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([history])
            if "/Dv/GetRepActiveHistory" in url:
                if "upListHistoryId=0" in url:
                    return url, 200, json.dumps(other)
                return url, 200, json.dumps(history)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                other_posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=other_request):
            other_result = poll.join_board(object())
        self.assertEqual(other_result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(other_posted[0]["upListHistoryId"], "555001")
        self.assertEqual(other_posted[0]["upListIdentity"], "86832381")
        self.assertEqual(other_posted[0]["rowVer"], "active-row")
        self.assertNotEqual(other_posted[0]["upListHistoryId"], "131943682")

        refused = []

        def missing_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([history])
            if "/Dv/GetRepActiveHistory" in url:
                blank = dict(history)
                blank["UpListIdentity"] = 0
                return url, 200, json.dumps(blank)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                refused.append(url)
                return url, 500, "Something went wrong (HTTP 500). Reference 5A452521"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=missing_request):
            missing = poll.join_board(object())
        self.assertEqual(refused, [])
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["status"], "refused")
        self.assertIn("id", missing["message"])

    def test_join_request_file_round_trip_and_state_join_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["XDG_STATE_HOME"] = tmp
            state_path = os.path.join(tmp, "state.json")
            os.environ["NEXTUP_UP_STATE"] = state_path
            try:
                Path(poll.join_file()).write_text('{"id":"1733800000000"}\n', encoding="utf-8")
                self.assertEqual(poll.peek_join(), "1733800000000")
                self.assertEqual(poll.take_join(), "1733800000000")
                self.assertEqual(poll.peek_join(), "")

                poll.save_state(
                    True,
                    [{"name": "Alex Kim", "time": "15:01", "point": True}],
                    "ok",
                    can_join=True,
                    joined=False,
                    join_result={"id": "1733800000000", "ok": False, "status": "refused", "message": "Store is closed"},
                )
                saved = json.loads(Path(state_path).read_text(encoding="utf-8"))
            finally:
                os.environ.pop("XDG_STATE_HOME", None)
                os.environ.pop("NEXTUP_UP_STATE", None)
        self.assertTrue(saved["canJoin"])
        self.assertFalse(saved["joined"])
        self.assertEqual(saved["join"], {
            "id": "1733800000000",
            "ok": False,
            "status": "refused",
            "message": "Store is closed",
        })
        self.assertFalse(saved["canLeave"])

    def test_mobile_fallback_when_desktop_disables_self_add(self):
        home_html = (
            '<input id="txbAuthUserId" value="99" />'
            '<input id="txbAuthUserName" value="Alex Kim" />'
            '<input id="txbAccordion" value=\''
            + json.dumps([{"DeviceTypeId": 2, "UpListConfigId": 42, "UpListName": "New", "DeviceKey": "DESK7-111111-1"}])
            + "' />"
        )
        desk_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="2" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="2" />
        <input id="DeviceKey" value="DESK7-111111-1" />
        <input id="ParentDeviceKey" value="DESK7" />
        <input id="IsAddActive" value="True" />
        <input id="txbIsUserAddAll" value="False" />
        <input id="IsAddSelfActive" value="False" />
        <input id="txbIsUserAddSelf" value="True" />
        <input id="IsRemoveActive" value="True" />
        <input id="txbIsUserRemoveAll" value="False" />
        <input id="IsRemoveSelfActive" value="False" />
        <input id="txbIsUserRemoveSelf" value="True" />
        """
        mob_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="2" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="DeviceKey" value="MOB7-222222-1" />
        <input id="IsAddActive" value="True" />
        <input id="txbIsUserAddAll" value="False" />
        <input id="IsAddSelfActive" value="True" />
        <input id="txbIsUserAddSelf" value="True" />
        <input id="IsRemoveActive" value="True" />
        <input id="txbIsUserRemoveAll" value="False" />
        <input id="IsRemoveSelfActive" value="True" />
        <input id="txbIsUserRemoveSelf" value="True" />
        """
        open_list = json.dumps([{"PositionList": [{"PersonId": 10, "FriendlyName": "Blair Chen", "StatusId": 41}]}])
        dev_list_calls = 0
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            nonlocal dev_list_calls
            if url.endswith("/"):
                return url, 200, home_html
            if "deviceType=2" in url:
                return url, 200, desk_html
            if "/Dv/GetDeviceList" in url:
                dev_list_calls += 1
                self.assertIn("parentKey=MOB7", url)
                return url, 200, json.dumps([
                    {"UpListConfigId": 43, "DeviceKey": "MOB7-222222-2"},
                    {"UpListConfigId": 42, "DeviceKey": "MOB7-222222-1"},
                ])
            if "deviceType=3" in url:
                self.assertIn("deviceKey=MOB7-222222-1", url)
                self.assertIn("lst=42", url)
                self.assertIn("p=99", url)
                return url, 200, mob_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetPersonHoldsByListHistoryId" in url:
                return url, 200, json.dumps({"IsOnHold": False, "IsCrmLock": False, "IsFinanceLock": False})
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, "[]"
            if "/Dv/GetRepActiveHistory" in url:
                return url, 200, "null"
            if url.endswith("/Dv/AddRep"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"Result": True, "Message": ""})
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.join_board(object())
            ctx = poll.find_board_context(object())
        self.assertEqual(result, {"ok": True, "status": "joined", "message": ""})
        self.assertEqual(dev_list_calls, 1)
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["deviceTypeId"], "3")
        self.assertEqual(posted[0]["deviceKey"], "MOB7-222222-1")
        self.assertTrue(ctx["canJoin"])
        self.assertTrue(ctx["canLeave"])
        self.assertEqual(ctx["deviceTypeId"], "3")

    def test_mobile_fallback_keeps_desktop_context_when_mobile_unavailable(self):
        desk_html = """
        <input id="UplistConfigId" value="42" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbDeviceType" value="2" />
        <input id="DeviceKey" value="DESK7-111111-1" />
        <input id="ParentDeviceKey" value="DESK7" />
        <input id="IsAddActive" value="True" />
        <input id="txbIsUserAddAll" value="False" />
        <input id="IsAddSelfActive" value="False" />
        <input id="txbIsUserAddSelf" value="True" />
        """

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, desk_html
            if "/Dv/GetDeviceList" in url:
                return url, 200, "[]"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            ctx = poll.find_board_context(object())
        self.assertIsNotNone(ctx)
        self.assertFalse(ctx["canJoin"])
        self.assertEqual(ctx["deviceTypeId"], "2")

    def test_leave_posts_off_shift_for_the_signed_in_row(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="DeviceKey" value="MOB7-222222-1" />
        <input id="IsRemoveSelfActive" value="True" />
        <input id="txbIsUserRemoveSelf" value="True" />
        <input id="ReturnGracePeriodTop" value="5" />
        <input id="ReturnGracePeriodBottom" value="9" />
        <input id="IsFinanceLink" value="True" />
        """
        open_list = json.dumps([{
            "PositionList": [
                {"PersonId": 10, "FriendlyName": "Blair Chen", "StatusId": 41, "PosRowVerString": "row-a"},
                {"PersonId": 99, "FriendlyName": "Alex Kim", "StatusId": 41, "PosRowVerString": "row-b"},
                {"PersonId": 20, "FriendlyName": "Casey Diaz", "StatusId": 41, "PosRowVerString": "row-c"},
            ]
        }])
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetRepOnListActiveHistory" in url or "/Dv/GetRepActiveHistory" in url:
                return url, 200, "[]"
            if url.endswith("/Dv/RemoveRep"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, "true"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.leave_board(object())
        self.assertEqual(result, {"ok": True, "status": "left", "message": ""})
        self.assertEqual(posted[0]["personId"], "99")
        self.assertEqual(posted[0]["statusId"], "15")
        self.assertEqual(posted[0]["statusName"], "Off Shift")
        self.assertEqual(posted[0]["position"], "1")
        self.assertEqual(posted[0]["curStatusId"], "41")
        self.assertEqual(posted[0]["rowVer"], "row-b")
        self.assertEqual(posted[0]["topRepId"], "10")
        self.assertEqual(posted[0]["nextRepId"], "20")
        self.assertEqual(posted[0]["upListRepCount"], "2")
        self.assertEqual(posted[0]["graceMin"], "9")
        self.assertEqual(posted[0]["deviceTypeId"], "3")
        self.assertEqual(posted[0]["isFinanceLink"], "true")

        def already_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, json.dumps([{"PositionList": [
                    {"PersonId": 10, "FriendlyName": "Blair Chen", "StatusId": 41}
                ]}])
            if "/Dv/GetRepOnListActiveHistory" in url or "/Dv/GetRepActiveHistory" in url:
                return url, 200, "[]"
            raise AssertionError("Should not remove someone who is not on the list: " + url)

        with mock.patch.object(poll, "request", side_effect=already_request):
            already = poll.leave_board(object())
        self.assertEqual(already, {"ok": True, "status": "already", "message": ""})

        def stale_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetRepOnListActiveHistory" in url or "/Dv/GetRepActiveHistory" in url:
                return url, 200, "[]"
            if url.endswith("/Dv/RemoveRep"):
                return url, 200, "98"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=stale_request):
            stale = poll.leave_board(object())
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["status"], "refused")
        self.assertIn("changed", stale["message"])

    def test_leave_clears_an_on_list_activity(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="IsRemoveSelfActive" value="True" />
        <input id="txbIsUserRemoveSelf" value="True" />
        <input id="IsJumpList" value="False" />
        <input id="IsBeta" value="False" />
        """
        open_list = json.dumps([{
            "PositionList": [
                {"PersonId": 10, "FriendlyName": "Blair Chen", "StatusId": 41, "PosRowVerString": "row-a"},
                {"PersonId": 99, "FriendlyName": "Alex Kim", "StatusId": 43, "IsBookMark": True, "PosRowVerString": "row-b"},
            ]
        }])
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetRepOnListActiveHistory" in url or "/Dv/GetRepActiveHistory" in url:
                return url, 200, "[]"
            if url.endswith("/Dv/RepRemoveOnListWithAppt"):
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, "True"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.leave_board(object())
        self.assertEqual(result, {"ok": True, "status": "left", "message": ""})
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0]["personId"], "99")
        self.assertEqual(posted[0]["position"], "1")
        self.assertEqual(posted[0]["rowVer"], "row-b")
        self.assertEqual(posted[0]["topRepId"], "10")
        self.assertEqual(posted[0]["upListRepCount"], "1")
        self.assertEqual(posted[0]["deviceTypeId"], "3")
        self.assertNotIn("statusId", posted[0])

        def stale_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, open_list
            if "/Dv/GetRepOnListActiveHistory" in url or "/Dv/GetRepActiveHistory" in url:
                return url, 200, "[]"
            if url.endswith("/Dv/RepRemoveOnListWithAppt"):
                return url, 200, "False"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=stale_request):
            stale = poll.leave_board(object())
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["status"], "refused")

    def test_leave_closes_an_open_record_before_off_shift(self):
        board_html = """
        <input id="UplistConfigId" value="42" />
        <input id="LocationId" value="7" />
        <input id="ServiceTypeCategoryId" value="1" />
        <input id="txbAuthUserId" value="99" />
        <input id="txbAuthUserName" value="Alex Kim" />
        <input id="TimeOffset" value="-5" />
        <input id="txbDeviceType" value="3" />
        <input id="IsRemoveSelfActive" value="True" />
        <input id="txbIsUserRemoveSelf" value="True" />
        <input id="ReturnGracePeriodTop" value="5" />
        <input id="ReturnGracePeriodBottom" value="9" />
        """
        board = json.dumps([{
            "PositionList": [
                {"PersonId": 99, "FriendlyName": "Alex Kim", "StatusId": 41, "PosRowVerString": "row-b"},
            ],
            "ActivityList": [{
                "PersonId": 99,
                "FriendlyName": "Alex Kim",
                "StatusId": 12,
                "StatusValue": "Appt/BeBack",
                "UpListHistoryId": 131943682,
                "ActRowVerString": "act-row",
                "UpListId": 42,
            }],
        }])
        history = {
            "PersonId": 99,
            "StatusId": 12,
            "StatusName": "Appt/BeBack",
            "UpListHistoryId": 131943682,
            "UpListIdentity": 0,
            "UpListId": 42,
            "RowVerString": "hist-row",
        }
        active = dict(history)
        active["UpListIdentity"] = 86832381
        order = []
        posted = []

        def fake_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([history])
            if "/Dv/GetRepActiveHistory" in url:
                return url, 200, json.dumps(active)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                order.append("return")
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, json.dumps({"IsValid": True})
            if url.endswith("/Dv/RemoveRep"):
                order.append("remove")
                posted.append(dict(poll.urllib.parse.parse_qsl(data.decode("utf-8"), keep_blank_values=True)))
                return url, 200, "true"
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=fake_request):
            result = poll.leave_board(object())
        self.assertEqual(result, {"ok": True, "status": "left", "message": ""})
        self.assertEqual(order, ["return", "remove"])
        self.assertEqual(posted[0]["upListHistoryId"], "0")
        self.assertEqual(posted[0]["upListIdentity"], "86832381")
        self.assertEqual(posted[0]["convertToAnotherId"], "15")
        self.assertEqual(posted[0]["convertToAnotherName"], "Off Shift")
        self.assertEqual(posted[0]["convertStatusId"], "12")
        self.assertEqual(posted[1]["statusId"], "15")
        self.assertEqual(posted[1]["statusName"], "Off Shift")

        def refused_request(_opener, url, data=None, headers=None, method=None):
            if url.endswith("/"):
                return url, 200, board_html
            if "/Dv/GetDisplayViewUpListConfig" in url:
                return url, 200, board
            if "/Dv/GetRepOnListActiveHistory" in url:
                return url, 200, json.dumps([history])
            if "/Dv/GetRepActiveHistory" in url:
                return url, 200, json.dumps(active)
            if "/Dv/GetDataTreeBtns" in url:
                return url, 200, json.dumps([{"ReturnButtons": [], "RemoveButtons": []}])
            if url.endswith("/Dv/UpListReturn"):
                return url, 500, "Something went wrong (HTTP 500). Reference 0B2CD8F2"
            if url.endswith("/Dv/RemoveRep"):
                raise AssertionError("Should not leave the list while the open record is still open")
            raise AssertionError("Unexpected URL: " + url)

        with mock.patch.object(poll, "request", side_effect=refused_request):
            refused = poll.leave_board(object())
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["status"], "refused")


if __name__ == "__main__":
    unittest.main()
