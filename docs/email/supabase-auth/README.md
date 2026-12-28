# Supabase Auth email templates

Paste each HTML file into Supabase under Authentication → Emails → Templates.
The files use the Aspirova shared transactional shell and the fixed public site
https://www.aspirova.org for the logo and footer links.

| File | Dashboard template | Suggested subject |
| --- | --- | --- |
| confirm-signup.html | Confirm signup | Confirm your email |
| reset-password.html | Reset password | Reset your password |
| magic-link.html | Magic link | Your sign-in link |
| change-email.html | Change email address | Confirm your new email |

reset-password.html links to the site's own reset page with a one-time token
({{ .RedirectTo }}#token_hash={{ .TokenHash }}), so the link works in any browser.
Keep that link in both the button and the fallback text: {{ .ConfirmationURL }}
finishes a reset only in the browser that asked for it. The other templates use
{{ .ConfirmationURL }}. Deploy the site before pasting a template whose link it
must understand.
These are dashboard handover files. The preview script only writes files.
