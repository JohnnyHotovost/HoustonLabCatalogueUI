import { useEffect, useState } from "react";
import { downloadCatalogueJson, fetchImportBackup, fetchImportBackups, getApiErrorMessage } from "../../api";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../ui/dialog";

export const ImportBackupsDialog = ({ token, onClose }) => {
  const [backups, setBackups] = useState([]);
  const [loading, setLoading] = useState(true);
  const [downloading, setDownloading] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    fetchImportBackups(token)
      .then((data) => { if (active) setBackups(data); })
      .catch((failure) => { if (active) setError(getApiErrorMessage(failure, "Zálohy se nepodařilo načíst. Zavři okno a otevři je znovu.")); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [token]);

  const handleDownload = async (backup) => {
    setDownloading(backup.id);
    setError("");
    try {
      const data = await fetchImportBackup(token, backup.id);
      downloadCatalogueJson(data, `katalog-zaloha-${backup.id}.json`);
    } catch (failure) {
      setError(getApiErrorMessage(failure, "Zálohu se nepodařilo stáhnout."));
    } finally {
      setDownloading("");
    }
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="rounded-2xl sm:max-w-xl" data-testid="import-backups-dialog">
        <DialogHeader>
          <DialogTitle>Zálohy před importem</DialogTitle>
          <DialogDescription>
            Stáhni požadovaný stav a otevři soubor tlačítkem Import v administraci.
            Tyto kopie obsahují odkazy a nastavení. Pro obnovu celé databáze použij samostatný databázový archiv.
          </DialogDescription>
        </DialogHeader>
        {loading ? <p role="status">Načítám zálohy…</p> : null}
        {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
        {!loading && !error && !backups.length ? <p className="text-sm text-slate-600">První záloha vznikne před importem.</p> : null}
        <ul className="space-y-3">
          {backups.map((backup) => (
            <li key={backup.id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 p-3">
              <div>
                <p className="text-sm font-medium">{new Date(backup.created_at).toLocaleString("cs-CZ")}</p>
                <p className="text-sm text-slate-600">Počet odkazů {backup.count}</p>
              </div>
              <Button type="button" variant="outline" disabled={Boolean(downloading)} onClick={() => handleDownload(backup)}>
                {downloading === backup.id ? "Stahuji…" : "Stáhnout"}
              </Button>
            </li>
          ))}
        </ul>
      </DialogContent>
    </Dialog>
  );
};
