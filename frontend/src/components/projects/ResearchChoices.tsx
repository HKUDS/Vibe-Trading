import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  api,
  paperApi,
  request,
  type PaperSummary,
  type ProjectIdea,
  type ProjectIdeaSummary,
} from "@/lib/api";
import { list, obj, displayDate, type Data } from "./researchInputs";
import Editor from "./ResearchEditor";

const field = "block w-full rounded-md border bg-background px-2 py-2 text-sm";
export function AccountChoices({
  idea,
  form,
  data,
  change,
  pair,
}: {
  idea: ProjectIdea;
  form: Data;
  data: Data;
  change: (v: Data) => void;
  pair: boolean;
}) {
  const { t } = useTranslation();
  const [accounts, setAccounts] = useState<PaperSummary[]>([]);
  const [others, setOthers] = useState<ProjectIdeaSummary[]>([]);
  const [other, setOther] = useState<Data>();
  const [failed, fail] = useState(false);
  const [pending, load] = useState(true);
  useEffect(() => {
    let live = true;
    Promise.all([paperApi.list(), pair ? api.getProject(idea.project_id) : undefined])
      .then(([rows, p]) => {
        if (!live) return;
        setAccounts(rows.filter((a) => !a.hidden));
        if (p)
          setOthers(
            p.ideas.filter(
              (i) => i.kind === "strategy" && i.idea_id !== idea.idea_id && i.universe === idea.universe,
            ),
          );
      })
      .catch(() => live && fail(true))
      .finally(() => live && load(false));
    return () => {
      live = false;
    };
  }, [idea, pair]);
  useEffect(() => {
    let live = true;
    if (!pair || !form.candidate) return;
    request<Data>("/api/projects/ideas/" + encodeURIComponent(String(form.candidate)) + "/research")
      .then((r) => live && setOther(r))
      .catch(() => live && fail(true));
    return () => {
      live = false;
    };
  }, [form.candidate, pair]);
  const account = (key: string, rows: Data[]) => {
    const options = rows.filter(
      (r) => r.binding && r.stage === "shadow" && accounts.some((a) => a.id === r.account),
    );
    return (
      <label className="block">
        {t(key === "original" ? "casebook.original" : "casebook.replacement")} · {t("casebook.account")}
        <select
          className={field}
          value={String(form[key] ?? "")}
          onChange={(e) => change({ ...form, [key]: e.target.value })}
        >
          <option value="">{options.length ? "—" : t("casebook.noAccount")}</option>
          {options.map((r) => (
            <option key={String(r.binding)} value={String(r.binding)}>
              {accounts.find((a) => a.id === r.account)?.label} · {displayDate(String(r.attached))}
            </option>
          ))}
        </select>
      </label>
    );
  };
  const { original, replacement, candidate, ...rest } = form;
  return (
    <>
      {failed && <p role="alert">{t("projects.loadError")}</p>}
      {pending ? (
        <p>{t("scheduled.loading")}</p>
      ) : pair ? (
        <>
          {account("original", list(data.stages))}
          <label className="block">
            {t("casebook.replacement")}
            <select
              className={field}
              value={String(candidate ?? "")}
              onChange={(e) => {
                setOther(undefined);
                change({ ...form, candidate: e.target.value, replacement: "" });
              }}
            >
              <option value="">{others.length ? "—" : t("projects.addIdea")}</option>
              {others.map((i) => (
                <option value={i.idea_id} key={i.idea_id}>
                  {i.title}
                </option>
              ))}
            </select>
          </label>
          {!!candidate &&
            (other ? account("replacement", list(other.stages)) : <p>{t("scheduled.loading")}</p>)}
          <Editor
            history={[]}
            name=""
            value={rest}
            change={(v) => change({ ...obj(v), original, replacement, candidate })}
          />
        </>
      ) : (
        <>
          <label className="block">
            {t("casebook.account")}
            <select
              value={String(form.account ?? "")}
              className={field}
              onChange={(e) => change({ ...form, account: e.target.value })}
            >
              <option value="">
                {t("casebook.watchOwn")} · {idea.instruments?.join(", ") || "—"}
              </option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.label} · {a.base_currency}
                </option>
              ))}
            </select>
          </label>
          <label className="block">
            {t("casebook.rule")}
            <textarea
              className={field}
              rows={3}
              value={String(form.rule ?? "")}
              onChange={(e) => change({ ...form, rule: e.target.value })}
            />
          </label>
        </>
      )}
    </>
  );
}
