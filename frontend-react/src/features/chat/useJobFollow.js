import { useEffect, useRef, useState } from "react";
import { api } from "../../api";

const activeJobKey = "sovereign-active-job";
const finished = ["done", "error", "cancelled"];

// Follows one queued or running answer. `onFinished` gets the final job, `onError` a failed cancel.
export function useJobFollow({ onFinished, onError }) {
  const [busy, setBusy] = useState(false);
  const [activeJob, setActiveJob] = useState(null); // { id, status, position, stages: [] }
  const stopRef = useRef(null);

  function finish(job) {
    stopRef.current?.();
    stopRef.current = null;
    localStorage.removeItem(activeJobKey);
    setBusy(false);
    setActiveJob(null);
    onFinished(job);
  }

  // Any progress event means the job has left the queue.
  function progress(changes) {
    setActiveJob((current) => current && { ...current, status: "running", ...changes(current) });
  }

  async function handleEvent(jobId, event) {
    if (event.type === "partial") {
      progress((current) => ({
        text: (event.offset ? (current.text || "").slice(0, event.offset) : "") + event.text,
      }));
    } else if (finished.includes(event.type)) {
      finish(await api.job(jobId));
    } else {
      // A reconnect can replay a step we already have.
      progress((current) => ({
        stages: current.stages.some((stage) => stage.index === event.index)
          ? current.stages
          : [...current.stages, event],
      }));
    }
  }

  async function followJob(jobId) {
    localStorage.setItem(activeJobKey, jobId);
    setBusy(true);
    let job;
    try {
      job = await api.job(jobId);
    } catch {
      localStorage.removeItem(activeJobKey);
      setBusy(false);
      return;
    }
    if (finished.includes(job.status)) {
      finish(job);
      return;
    }
    setActiveJob({ id: jobId, status: job.status, position: job.position, stage: job.stage, stages: [],
      agent: job.params?.agent }); // an answer with tools can also be cancelled while it runs
    stopRef.current?.();
    stopRef.current = api.followJob(jobId, (event) => handleEvent(jobId, event));
  }

  // If the page was closed or the phone locked while a job was running,
  // pick it up again where it left off.
  useEffect(() => {
    const pending = localStorage.getItem(activeJobKey);
    // Resuming is synchronisation with a job that runs on the server.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (pending) followJob(pending);
    return () => stopRef.current?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // While waiting in the queue, refresh our place in line (guests take turns,
  // and the GPU may be cooling down) so the wait never looks frozen.
  useEffect(() => {
    if (activeJob?.status !== "queued") return undefined;
    const timer = setInterval(() => {
      api.job(activeJob.id).then((job) => {
        setActiveJob((current) =>
          current && current.status === "queued" ? { ...current, position: job.position, stage: job.stage } : current
        );
      }).catch(() => {});
    }, 4000);
    return () => clearInterval(timer);
  }, [activeJob?.id, activeJob?.status]);

  async function cancelJob() {
    if (!activeJob) return;
    try {
      await api.cancelJob(activeJob.id);
    } catch (requestError) {
      onError(requestError.message);
    }
  }

  return { busy, setBusy, activeJob, followJob, cancelJob };
}
