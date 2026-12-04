import { useState } from "react";
import { Button } from "../ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../ui/dialog";

export const ImportDialog = ({ preview, saving, error, onConfirm, onCancel }) => {
  const [confirmEmpty, setConfirmEmpty] = useState(false);
  const isEmpty = preview.import_count === 0;

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !saving) onCancel(); }}>
      <DialogContent className="rounded-2xl" data-testid="import-preview-dialog">
        <DialogHeader>
          <DialogTitle>Nahradit katalog ze souboru?</DialogTitle>
          <DialogDescription className="break-words">
            Soubor {preview.filename} nahradí všechny současné odkazy, jejich loga, pořadí a počty kliknutí.
            Před změnou se uloží samostatná záloha.
          </DialogDescription>
        </DialogHeader>
        <dl className="grid grid-cols-2 gap-4 rounded-xl bg-slate-50 p-4">
          <div>
            <dt className="text-sm text-slate-600">Současné odkazy</dt>
            <dd className="text-2xl font-semibold" data-testid="import-current-count">{preview.current_count}</dd>
          </div>
          <div>
            <dt className="text-sm text-slate-600">Po importu</dt>
            <dd className="text-2xl font-semibold" data-testid="import-next-count">{preview.import_count}</dd>
          </div>
        </dl>
        {preview.settings_changed ? <p className="text-sm">Soubor také změní nastavení rozcestníku.</p> : null}
        {isEmpty ? (
          <label className="flex items-start gap-3 rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-900">
            <input
              type="checkbox"
              checked={confirmEmpty}
              onChange={(event) => setConfirmEmpty(event.target.checked)}
              disabled={saving}
              className="mt-1 h-4 w-4 shrink-0"
              data-testid="import-confirm-empty"
            />
            Chci vyprázdnit katalog a odstranit všechny současné odkazy.
          </label>
        ) : null}
        {error ? <p role="alert" className="text-sm text-red-700">{error}</p> : null}
        <DialogFooter className="gap-2">
          <Button type="button" variant="outline" disabled={saving} onClick={onCancel} data-testid="import-cancel">Zrušit</Button>
          <Button
            type="button"
            variant={isEmpty ? "destructive" : "default"}
            disabled={saving || Boolean(error) || (isEmpty && !confirmEmpty)}
            onClick={() => onConfirm(confirmEmpty)}
            data-testid="import-confirm"
          >
            {saving ? "Importuji…" : isEmpty ? "Vyprázdnit katalog" : "Nahradit katalog"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};
