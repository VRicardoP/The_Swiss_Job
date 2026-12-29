import { useState } from "react";
import { KeyRound } from "lucide-react";
import { useChangePassword } from "../hooks/useAuth";
import { Button, Input } from "./ui";

const MIN_PASSWORD = 8;

export default function ChangePasswordForm() {
  const change = useChangePassword();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const mismatch = repeat !== "" && next !== repeat;
  const canSubmit = current !== "" && next.length >= MIN_PASSWORD && next === repeat;

  function handleSubmit(e) {
    e.preventDefault();
    if (canSubmit) change.mutate({ currentPassword: current, newPassword: next });
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      <Input
        label="Current password"
        type="password"
        autoComplete="current-password"
        value={current}
        onChange={(e) => setCurrent(e.target.value)}
      />
      <Input
        label="New password"
        type="password"
        autoComplete="new-password"
        value={next}
        onChange={(e) => setNext(e.target.value)}
        hint={`At least ${MIN_PASSWORD} characters.`}
      />
      <Input
        label="Repeat new password"
        type="password"
        autoComplete="new-password"
        value={repeat}
        onChange={(e) => setRepeat(e.target.value)}
        error={mismatch ? "Passwords do not match" : undefined}
      />
      {change.isError && (
        <p role="alert" className="text-sm text-error">
          {change.error.message}
        </p>
      )}
      <Button
        type="submit"
        variant="secondary"
        leftIcon={<KeyRound className="h-4 w-4" />}
        loading={change.isPending}
        disabled={!canSubmit}
      >
        Change password
      </Button>
    </form>
  );
}
