# Two-step sign-in is required for the people in charge (r348)

## Who and when
Owners, executives, bookkeepers and accountants (anyone with one of those roles, even alongside another) must use two-step sign-in: after their password, a 6-digit code from an authenticator app on their phone. A login with no employee record that is a superuser counts as an owner.

Nothing changes until an owner picks a date at **Setup > Branding > Sign-in security > Require two-step sign-in from**.
- **Before the date:** those people see a reminder once a day.
- **From the date:** they can only reach the **Two-step sign-in** page (and sign out and change their password) until it is on. Setting it up takes about two minutes and then everything opens again. They cannot switch it off afterwards.
- Everyone else is unaffected. Leave the date empty to switch the requirement off again.

## Suggested way to start
1. Tell the affected people what is coming and that they need an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password...).
2. Set the date about a week ahead, so the reminder reaches everyone.
3. Check **Setup > Users**: the **Two-step** and **Must use two-step** columns show who has it and who must.
4. Make sure there are at least **two owners** who have it set up, so one lost phone never locks the business out.

## If someone loses their phone
- **From Users:** an owner selects the login and uses **Switch off two-step sign-in (lost phone)**. The person is asked to set it up again the next time they open Topside.
- **If no owner can** (the only owner lost their phone and their recovery codes): in Render's Shell run `python manage.py reset_two_step <username>`.
- **Emergency off-switch for everyone:** set `CRM_REQUIRE_TWO_STEP=0` in Render's Environment and redeploy. The requirement stays off until it is removed. Use it only if people are locked out.
- Each person is given 8 one-time recovery codes when they switch it on. They work in the Two-step code box at sign-in instead of an app code. Keep them somewhere safe.

## Code
`core/two_step.py` (`required_for`, `state`, `locked_in`), `core/middleware.py` (`RequireTwoStep`), the setting `BrandSettings.two_step_required_from`, `core/management/commands/reset_two_step.py`; tests in `core/tests/test_two_step_required.py`.
