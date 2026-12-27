"use client";

import { GraduationCap } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { SettingsCard, SettingsRow } from "@/components/account/primitives";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { updateAccount } from "@/lib/api";
import { COUNTRIES, getCountry } from "@/lib/countries";
import { STAGE_OPTIONS } from "@/lib/eligibility";
import { CLEARED_DETAILS, DEGREE_OPTIONS, MODE_LABELS } from "@/lib/eligibilityComparison";
import { toast } from "@/lib/toast";
import type { AccountMe, EligibilityDetails, EligibilityMode } from "@/lib/types";

const MAX_AUTHORIZATION_COUNTRIES = 12;
const AUTHORIZATION_COUNTRIES = COUNTRIES.filter(country => country.code !== "XK");

function commaList(value: string) {
  const entries = value.split(",").map(item => item.trim()).filter(Boolean);
  return entries.length ? entries : null;
}

export default function EligibilityDetailsCard({ account, accessToken, onSave }: {
  account: AccountMe;
  accessToken: string;
  onSave: (account: AccountMe, cleared: boolean) => void;
}) {
  const profile = account.field_profile;
  const [busy, setBusy] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [authorizationDraft, setAuthorizationDraft] = useState<string[] | null>(null);
  const [countryToAdd, setCountryToAdd] = useState("");
  const countrySelect = useRef<HTMLSelectElement>(null);
  const authorization = authorizationDraft ?? profile?.work_authorization ?? [];
  const atLimit = authorization.length >= MAX_AUTHORIZATION_COUNTRIES;

  function addCountry() {
    if (!countryToAdd || atLimit || authorization.includes(countryToAdd)) return;
    setAuthorizationDraft([...authorization, countryToAdd]);
    setCountryToAdd("");
    if (authorization.length + 1 < MAX_AUTHORIZATION_COUNTRIES) countrySelect.current?.focus();
  }

  async function save(details: EligibilityDetails, cleared = false) {
    setBusy(true);
    try {
      const updated = await updateAccount(accessToken, {
        field_profile: details,
        ...(cleared ? { college: null, graduation_year: null } : {}),
      });
      onSave(updated, cleared);
      setAuthorizationDraft(null);
      setCountryToAdd("");
      setConfirmClear(false);
      toast.success(cleared ? "Eligibility details cleared" : "Eligibility details saved");
    } catch {
      toast.error("Check the entries and try saving again.");
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    void save({
      stage: (data.get("stage") || null) as EligibilityDetails["stage"],
      degree: (data.get("degree") || null) as EligibilityDetails["degree"],
      work_authorization: authorization.length ? authorization : null,
      preferred_locations: commaList(String(data.get("preferred_locations"))),
      eligibility_mode: data.get("eligibility_mode") as EligibilityMode,
    });
  }

  const selectClass = "min-h-11 w-full rounded-md border border-border bg-background px-3 text-sm";
  return (
    <SettingsCard icon={GraduationCap} title="Eligibility details" description="These details are optional. Matches compares them with stated requirements. Digests skip conflicts with your details. Saved-search alerts skip conflicts with your saved filters.">
      <form key={JSON.stringify(profile)} onSubmit={submit}>
        <fieldset disabled={busy || confirmClear} className="divide-y divide-border">
          <SettingsRow label="Study level" htmlFor="eligibility-stage">
            <select id="eligibility-stage" name="stage" defaultValue={profile?.stage ?? ""} className={selectClass}>
              <option value="">Not set</option>
              {STAGE_OPTIONS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
            </select>
          </SettingsRow>
          <SettingsRow label="Degree" htmlFor="eligibility-degree" description="Select the degree you are studying for or already hold.">
            <select id="eligibility-degree" name="degree" defaultValue={profile?.degree ?? ""} className={selectClass}>
              <option value="">Not set</option>
              {DEGREE_OPTIONS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
            </select>
          </SettingsRow>
          <SettingsRow label="Work authorization" htmlFor="eligibility-authorization" align="start" description="Add up to 12 countries where you may work.">
            <div className="flex gap-2">
              <select ref={countrySelect} id="eligibility-authorization" className={selectClass}
                value={countryToAdd} disabled={atLimit} onChange={event => setCountryToAdd(event.target.value)}>
                <option value="">{atLimit ? "12 countries added" : "Choose a country"}</option>
                {AUTHORIZATION_COUNTRIES.filter(country => !authorization.includes(country.code)).map(country =>
                  <option value={country.code} key={country.code}>{country.name}</option>)}
              </select>
              <Button type="button" variant="outline" className="min-h-11" onClick={addCountry} disabled={!countryToAdd || atLimit}>Add</Button>
            </div>
            {authorization.length > 0 && <ul className="mt-2 flex flex-wrap gap-2" aria-label="Countries added">
              {authorization.map(code => {
                const name = getCountry(code)?.name ?? code;
                return <li key={code}><Button type="button" variant="outline" className="min-h-11"
                  aria-label={"Remove " + name} onClick={() => {
                    setAuthorizationDraft(authorization.filter(value => value !== code));
                    requestAnimationFrame(() => countrySelect.current?.focus());
                  }}>{name} <span aria-hidden="true">×</span></Button></li>;
              })}
            </ul>}
          </SettingsRow>
          <SettingsRow label="Preferred locations" htmlFor="eligibility-locations" description="Enter up to 10 places, separated by commas. Matches in these places appear first within each group.">
            <Input id="eligibility-locations" name="preferred_locations" maxLength={818} defaultValue={profile?.preferred_locations?.join(", ")} />
          </SettingsRow>
          <SettingsRow label="What to show in Matches" htmlFor="eligibility-mode">
            <select id="eligibility-mode" name="eligibility_mode" defaultValue={profile?.eligibility_mode ?? "show"} className={selectClass}>
              {Object.entries(MODE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </SettingsRow>
          <div className="flex flex-wrap gap-2 pt-4">
            <Button type="submit" disabled={busy}>{busy ? "Saving…" : "Save"}</Button>
            <Button type="button" variant="outline" onClick={() => setConfirmClear(true)}>Clear eligibility details</Button>
          </div>
        </fieldset>
      </form>
      {confirmClear && (
        <div className="mt-3 space-y-2" role="group" aria-label="Confirm clearing eligibility details">
          <p className="text-sm">Clear these details, your college and your graduation year?</p>
          <Button type="button" variant="destructive" disabled={busy} onClick={() => void save(CLEARED_DETAILS, true)}>Confirm clear</Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={() => setConfirmClear(false)}>Cancel</Button>
        </div>
      )}
    </SettingsCard>
  );
}
