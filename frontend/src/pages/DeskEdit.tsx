import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { DeskEditor } from "@/components/desk/DeskEditor";
import { deskPage } from "@/components/desk/ui";
import type { DeskDefinition, DeskRoleLibrary } from "@/components/desk/types";

export function DeskEdit() {
  const { t } = useTranslation();
  const [query] = useSearchParams();
  const id = query.get("id") ?? "";
  const [content, setContent] = useState<{ definition: DeskDefinition; library: DeskRoleLibrary }>();
  const [error, setError] = useState("");
  const editable = id.startsWith("user/");

  useEffect(() => {
    if (!editable) return;
    let active = true;
    setError("");
    Promise.all([api.desk.definition(id), api.desk.roles()]).then(([definition, library]) => {
      if (active) setContent({ definition, library });
    }).catch((error: Error) => { if (active) setError(error.message); });
    return () => { active = false; };
  }, [editable, id]);

  if (editable && content?.definition.definition_id === id) {
    return <DeskEditor key={id} initial={content.definition} library={content.library} />;
  }
  return <div className={deskPage}>
    <Link to="/desk" className="text-sm text-primary underline underline-offset-4">{t("desk.back")}</Link>
    {editable && !error ? <p role="status">{t("desk.loading")}</p> :
      <p role="alert">{error || t("desk.chooseSaved")}</p>}
  </div>;
}
