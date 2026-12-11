import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";
import { api } from "@/lib/api";
import { DeskEditor } from "@/components/desk/DeskEditor";
import { deskErrorKey, deskPage, type DeskErrorKey } from "@/components/desk/ui";
import type { DeskDefinition, DeskRoleLibrary } from "@/components/desk/types";

function EditDefinition({ id }: { id: string }) {
  const { t } = useTranslation();
  const [content, setContent] = useState<{ definition: DeskDefinition; library: DeskRoleLibrary }>();
  const [error, setError] = useState<DeskErrorKey>();
  const editable = id.startsWith("user/");

  useEffect(() => {
    if (!editable) return;
    let active = true;
    setError(undefined);
    Promise.all([api.desk.definition(id), api.desk.roles()]).then(([definition, library]) => {
      if (active) setContent({ definition, library });
    }).catch((error) => { if (active) setError(deskErrorKey(error)); });
    return () => { active = false; };
  }, [editable, id]);

  if (editable && content?.definition.definition_id === id) {
    return <DeskEditor key={id} initial={content.definition} library={content.library} />;
  }
  return <div className={deskPage}>
    <Link to="/desk" className="text-sm text-primary underline underline-offset-4">{t("desk.back")}</Link>
    {editable && !error ? <p role="status">{t("desk.loading")}</p> :
      <p role="alert" className="text-sm text-destructive">{t(error ?? "desk.chooseSaved")}</p>}
  </div>;
}

export function DeskEdit() {
  const [query] = useSearchParams();
  const id = query.get("id") ?? "";
  return <EditDefinition key={id} id={id} />;
}
