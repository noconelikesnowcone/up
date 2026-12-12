# Nextup

How the reader talks to Nextup, and what the live site showed while Join and Leave were being built. The installed reader is `poll.py`. It signs in on its own. Chromium does not have to be open. `extension/` and `host.py` are an older path that is not part of the install.

The site is ASP.NET MVC at `https://login.thenextup.com`. The reader stays on that host. `mob.thenextup.com` is the same application on another name. A separate API host, `v1.nu-api.com`, is declared in the page config and is not used here.

## Session

Sign-in is a browser session. The cookie that matters is `.ASPXAUTH`, stored in a Mozilla cookie jar at `~/.local/state/omarchy/giaodn.up/session.txt`.

`POST /Account/VerifyUserName` with `{"userName": ...}` decides the next step:

- `false` means Nextup wants a text or email code.
- `Account doesn't exist!` means the username was rejected.
- Anything else means the password is the right secret.

`POST /Account/Login` takes the form fields `__RequestVerificationToken`, `UserName`, `Password`, and `PasswordReset`. `PasswordReset` is `true` when the secret is a one-time code. The username and password stay in 1Password. The process asks the 1Password CLI for them when it has to sign in, then drops them. A code is used once and is not kept.

A page is still the login page when it has a `UserName` field and no `UplistConfigId`.

## Home and the device list

`GET /` is the signed-in home page. Hidden inputs on it include `txbAuthUserId`, `txbPersonId`, `txbAuthUserName`, and `txbAccordion`. `txbAccordion` is JSON for the location's devices. Each device has `DeviceTypeId`, `DeviceKey`, `UpListConfigId`, and `UpListName`.

Device types, from `Dv.js`:

| Id | Name |
| --- | --- |
| 1 | Kiosk |
| 2 | Desktop |
| 3 | Mobile |

`hdnBeta` containing `dv3` selects the `Dv3` controller. Otherwise the controller is `Dv`.

The reader prefers a desktop device whose list name is `New`, then any desktop device, then the first device that has a key.

Built-in device keys use prefixes. `Device.js` disables editing of keys that start with `DESK` or `MLD`. A desktop child key looks like `DESK####-######-#`. Its `ParentDeviceKey` is the shorter `DESK####`. `Dv.js` treats a key that starts with `MOB` as a mobile device and skips the floor-monitor SignalR send for it.

## Why desktop Join was refused

The first Join posted as the desktop device and came back `disallowed` before any `AddRep` call. The desktop board at this location had:

- `IsAddActive` true, so the list allows adding someone.
- `txbIsUserAddAll` false, so this user cannot add other people.
- `IsAddSelfActive` false, so this desktop device has Add Self turned off.
- `txbIsUserAddSelf` true, so the user is allowed to add themselves.

`Dv.js` allows the add panel when the list's add switch is on and the user can add anyone or themselves, or when that switch is off and both the device's Add Self switch and the user's Add Self permission are on. The same rule is what the reader uses for `canJoin`. Server-side, `POST /Dv/AddRep` checks the device named by `deviceKey`. On a device with Add Self off, the page tells the user "Adding yourself is turned off for this device."

The same split showed up for removal. Desktop had `IsRemoveActive` true, `IsRemoveSelfActive` false, and `txbIsUserRemoveSelf` true. Mobile had `IsRemoveSelfActive` true.

Home tiles (`deviceType=2` with `lst`, `p`, `v=1`, `hp=1`) and the extension panel (`ext=1`) still loaded the desktop device. Add Self stayed off. `deviceType=3` with only a list id, or with a guessed `MOB_` key, did not load a board.

## Finding the mobile device

Replacing `DESK` with `MLD` on either the child key or the parent key did not find a device. `GET /Dv/GetDeviceList` for those keys returned an empty list.

Replacing `DESK` with `MOB` on the parent key did. `GET /Dv/GetDeviceList?parentKey=MOB…` returned one child per list: `DeviceChildId`, `DeviceName`, `UpListConfigId`, and a `DeviceKey` shaped `MOB####-######-#`.

Opening `/Dv?deviceType=3&deviceKey=<that child>` by itself redirected to `/NoAccess` with `Device configuration was NOT found`. The board loaded when the list and the person were named too:

`/Dv?deviceType=3&deviceKey=<mobile child>&lst=<UpListConfigId>&p=<person id>`

That page came back `txbDeviceType=3`, `IsAddSelfActive=True`, and `IsRemoveSelfActive=True`. Loading the same mobile key as `deviceType=2` also showed Add Self on. The reader still posts with `deviceTypeId=3`, so the write is the mobile device.

The reader does this only when the desktop board refuses the action and the user holds the matching self permission. It caches the mobile child key for that parent and list. If the mobile page does not grant the permission the desktop lacked, the desktop context is kept and the button stays disabled.

## The position list

`GET /Dv/GetDisplayViewUpListConfig` returns the board. The query uses `upListConfigId`, `timeOffset`, `isShowNonOpp`, `deviceTypeId`, `selViewType=1`, an empty `strDate`, `viewId`, and `cache=false`. The payload's first object has `PositionList` and `ActivityList`.

Ordering follows the on-screen board after a manual refresh. Rows in the down band (`StatusId` from 11 through 20) are dropped unless the shift is fixed-on (`ShiftTypeId` 1), the row is bookmarked, or the status is 43 or 44 with a leap-frog type. Leap-frog types 1 and 2 hold a seat. Activity rows, guest names, and phone numbers are ignored. People already with a guest stay on the floor board and are not listed here.

`RotationTime` is the turn end. The reader keeps `HH:mm` as written and does not shift it into another timezone. Only the person at the top gets that clock. The bar prints it with `timeFormat` from `shell.json`. The bar shows the given names of the first two people. The panel lists every full name.

A name that contains `<` or `>` is dropped whole, so stripping a tag cannot leave a URL. The panel's detail line is its own text because the shell hero subtitle is one uppercase line and cuts the rest off.

## Adding yourself

`POST /Dv/AddRep` is form-encoded. The body carries the list, the signed-in person, `authName`, `timeOffset`, `locationId`, `serviceTypeCategoryId`, `upListRepCount`, `deviceTypeId`, `deviceKey`, leap-frog presence, and the finance, jump, guest-queue, and paga flags from the board. `prMin` and `prSec` are 0. `rowVer` is empty. `jumpFromListId` is 0.

When the page has `txbAddDeviceKey`, that key replaces `DeviceKey` and the post adds `ruleDeviceTypeId=2`. That is the extension panel's path in `Dv.js`. The boards probed here did not set it.

Before the post, `GET /Dv/GetPersonHoldsByListHistoryId?personId=…&listHistoryId=0` is checked. `IsOnHold`, `IsCrmLock`, or `IsFinanceLock` blocks the add. A person already on the visible position list is left alone.

The success body is JSON `{"Result": true|false, "Message": "…"}`.

Before that post, Join looks for an open row. No open row means Join posts `AddRep`.

A record with a person is an open activity that `AddRep` now refuses to close unanswered. When that record is not an Appt/BeBack, Join answers it with `POST /Dv/UpListReturn` when `GET /Dv/GetDataTreeBtns` has exactly one conversion for that status, and that conversion is an auto-return or asks no further questions. The open status is `statusId`. The conversion is `convertStatusId`. `IsValid` false means the row changed. A record on another list is followed by `POST /Dv/JumpOnListToOnList` onto this list. That record comes from `GET /Dv/GetRepActiveHistory` with `upListHistoryId` 0, the same call the add button makes so a stale clicked row cannot hide this person's open record.

An open Appt/BeBack is named on the activity list in the board payload (`ActivityList`: `UpListHistoryId`, `StatusValue`). Join asks `GET /Dv/GetRepOnListActiveHistory` with `upListHistoryId` 0, then with that activity's history id if the first reply does not include it. That history row is where `UpListIdentity` and `RowVerString` come from. When the history row's `UpListIdentity` is missing or 0, Join asks `GET /Dv/GetRepActiveHistory` with `upListHistoryId` 0, then with the activity history id. That is the record the add button reads before the plate. `UpListReturn` posts that record's `UpListIdentity`. It does not post the activity history id from the row that had no identity: that pair comes back HTTP 500. A different history id on the active record is posted with it. The same id, or none, is posted as 0, which is the add button's history id when no activity row was clicked. Turn-from and turn-to are 0 on this post. Bookmark statuses 43 and 44 are posted as 12 and 13. Join does not post `UpListReturn` while `UpListIdentity` is still 0. That post comes back HTTP 500. Join is only offered when the person is not already on the position list, so the close is `POST /Dv/UpListReturn`, the same post the add button makes after the plate. `UpListReturnOnListCheckin` is the bookmark path for someone already sitting on the list. Calling it with no position row comes back as HTTP 500. The body uses the history row's `UpListIdentity`, `UpListId`, `UpListHistoryId`, and `RowVerString`. `ActRowVerString` is the row version only when the history reply has none. The body always includes `yesNoArray`, empty when there is no road-to-sale answer. When the appointment has an opportunity type, the visit category is the board's `ServiceTypeCategoryId`. Otherwise it is 1. The completion is the appointment, status 12, even when Be Back is also offered and even when the button asks a visit type or another question. Those extra answers stay blank. `IsValid` false means the row changed. A failure from the on-list history lookup does not stop the join when the active record still has an id. Any other open row with two or more conversions, or one that still asks a visit type, source, manager intro, or extra question, is left for Nextup. The panel says there is an open record to answer.

## Leaving as Off Shift

Removal is a reason picked from the list's button tree. `GET /Dv/GetDataTreeBtns?listId=…&deviceTypeId=…&isShowNonOpp=…` returns `RemoveButtons`. On the list that was probed, the buttons were:

| StatusId | Name | OpportunityTypeId | Removes from the list | Bookmark |
| --- | --- | --- | --- | --- |
| 11 | Walk-In | 1 | yes | no |
| 12 | Appt/BeBack | 1 | yes | yes |
| 13 | Delivery | 2 | yes | yes |
| 16 | SALES CALL | 2 | yes | yes |
| 14 | Missed | 0 | yes | no |
| 15 | Off Shift | 0 | yes | no |
| 30 | MEAL | 0 | no | yes |

`Dv.js` posts a plain up-list row to `POST /Dv/RemoveRep`. Leave sends Off Shift: `statusId` 15, `statusName` `Off Shift`, `opportunityTypeId` 0. Walk-In, Appointment, Delivery, and the other reasons are not offered.

Before that remove, Leave looks for an open record the same way Join does. When one is there, Leave posts `UpListReturn` and sets `convertToAnotherId` to 15, Off Shift, instead of 41, On List. The identity and history id follow the Join rules, including history id 0 when the activity row has no identity. The seat is removed only after that post succeeds. A record Join would leave for Nextup to answer stops Leave as well.

The rest of the body is the shape `Dv.js` builds in `uplist.move.remove`: list id in `upListId`, the person's current `curStatusId` and `PosRowVerString` as `rowVer`, their zero-based seat as `position`, the next two people as `topRepId` and `nextRepId`, and `upListRepCount` after this person is gone. `graceMin` is `ReturnGracePeriodTop` for the first seat and `ReturnGracePeriodBottom` otherwise. Both were 5 minutes on the board that was probed. `withCustomer` is false.

A row that is still on the position list while holding an activity is different. `Dv.js` calls that an on-list activity: `IsBookMark`, status 43 (appointment / be-back), or status 44 (delivery). The opportunity menu, including Off Shift, is hidden for that row. The action the page shows is Remove Opportunity, and it posts `POST /Dv/RepRemoveOnListWithAppt` instead of `RemoveRep`. The body is `locationId`, `upListId`, `personId`, `timeOffset`, `position`, `upListRepCount` after this person, `topRepId`, `isJumpList`, `isLeapFrogPresent`, `rowVer`, `isBeta`, and `deviceTypeId`. `False` means the row changed. Anything else means the activity was cleared and the person left the list. The reader takes this path when the signed-in row is an on-list activity, and the panel hint says so.

`RemoveRep` answers with a bare code, not the `Result` object used by `AddRep`:

- `97` means a rotation is in progress.
- `98` means someone else changed the row.
- `99` means the client should reload.
- `true` means the remove was written.

`canLeave` uses the same shape as add: the list's remove switch plus permission to remove anyone, or the device's Remove Self switch plus permission to remove yourself. The button is offered only while the signed-in person is on the visible position list.

## What is stored

`~/.local/state/omarchy/giaodn.up.json` holds the time of the reading, whether the board was open, up to 40 names with a clock and a point flag, `canJoin`, `canLeave`, `joined`, `activity` when that row is an on-list activity, and the last Join or Leave result. Passwords, device keys, and guest fields are not written there.
