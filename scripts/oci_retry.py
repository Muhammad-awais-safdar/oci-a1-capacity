#!/usr/bin/env python3

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta

STACK_ID = "ocid1.ormstack.oc1.ap-mumbai-1.amaaaaaa2fnipmya5yxutzqdto7mglcrha7alrbrjo6cfkvpnw6ae7sr52qa"
COMPARTMENT_ID = "ocid1.tenancy.oc1..aaaaaaaakpksmwdnmsjpdvbp6juxf73vb7bjfkzqjse5chfcm7g2ao5gjika"
VM_NAME = "awais-ubuntu"
MAX_APPLY_ATTEMPTS = 0  # 0 means unlimited retries for recognised capacity failures.

ENABLE_APPLY = os.getenv("OCI_ENABLE_APPLY", "false").lower() == "true"


def stop(message):
    print(f"STOP: {message}")
    sys.exit(0)


def run_oci(*args):
    command = ["oci", *args, "--output", "json"]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True
    )

    if result.returncode != 0:
        raise RuntimeError(
            "OCI CLI command failed:\n" + result.stderr.strip()
        )

    # OCI CLI may print no stdout for a successful empty list response.
    if not result.stdout.strip() and "list" in args:
        return {"data": []}

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        print("OCI command:", " ".join(args))
        print("Exit code:", result.returncode)
        print("STDOUT preview:", repr(result.stdout[:1200]))
        print("STDERR preview:", repr(result.stderr[:1200]))
        raise RuntimeError(
            f"OCI CLI returned invalid JSON: {error}"
        )


def flatten(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(flatten(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(flatten(v) for v in value)
    return ""


def job_operation(job):
    details = job.get("job-operation-details") or {}
    return (job.get("operation") or details.get("operation") or "").upper()


def job_time(job):
    return job.get("time-created") or ""


def get_jobs():
    result = run_oci(
        "resource-manager", "job", "list",
        "--stack-id", STACK_ID,
        "--all"
    )
    return result.get("data", [])


def get_job_logs(job_id):
    result = run_oci(
        "resource-manager", "job", "get-job-logs",
        "--job-id", job_id,
        "--type", "TERRAFORM_CONSOLE",
        "--all"
    )
    return flatten(result)


def create_plan():
    run_id = os.getenv("GITHUB_RUN_ID", "manual")
    print("Creating a new Terraform Plan job...")

    result = run_oci(
        "resource-manager", "job", "create-plan-job",
        "--stack-id", STACK_ID,
        "--display-name", f"awais-auto-plan-{run_id}"
    )

    job_id = result.get("data", {}).get("id")
    if not job_id:
        raise RuntimeError("Plan job was created but its ID was not returned.")

    print(f"Plan job submitted: {job_id}")
    print("GitHub will check its status on the next scheduled run.")


def validate_plan(plan_job):
    job_id = plan_job["id"]
    print(f"Checking successful Plan job: {job_id}")

    log = get_job_logs(job_id)

    checks = {
        "one resource addition only": re.search(
            r"Plan:\s*1 to add,\s*0 to change,\s*0 to destroy\.",
            log
        ),
        "A1 Flex shape": "VM.Standard.A1.Flex" in log,
        "2 OCPUs": re.search(r"\bocpus\s*=\s*['\"]?2['\"]?", log),
        "12 GB RAM": re.search(
            r"\bmemory_in_gbs\s*=\s*['\"]?12['\"]?",
            log
        ),
    }

    for label, passed in checks.items():
        print(f"{'PASS' if passed else 'FAIL'}: {label}")

    if not all(checks.values()):
        stop("Terraform Plan does not match the expected VM configuration. Manual review required.")


def is_capacity_failure(job):
    log = get_job_logs(job["id"]).lower()

    # Intentionally narrow: do not retry unknown errors.
    return (
        "out of capacity for shape vm.standard.a1.flex" in log
    )


def create_apply(plan_job):
    plan_id = plan_job["id"]

    print(f"Submitting Apply using Plan job: {plan_id}")

    result = run_oci(
        "resource-manager", "job", "create-apply-job",
        "--stack-id", STACK_ID,
        "--execution-plan-strategy", plan_id
    )

    apply_id = result.get("data", {}).get("id")
    if not apply_id:
        raise RuntimeError(
            "Apply job was submitted but its ID was not returned."
        )

    print(f"Apply job submitted: {apply_id}")
    

def main():
    print("========== OCI A1 CAPACITY RETRY ==========")
    print(f"Apply enabled: {ENABLE_APPLY}")

    # 1. Never create a duplicate named VM.
    instances = run_oci(
        "compute", "instance", "list",
        "--compartment-id", COMPARTMENT_ID,
        "--all"
    ).get("data", [])

    matching_instances = [
        item for item in instances
        if item.get("display-name") == VM_NAME
        and item.get("lifecycle-state", "").upper() != "TERMINATED"
    ]

    if matching_instances:
        stop("An instance named awais-ubuntu already exists. No further attempts.")

    # 2. Read Resource Manager jobs.
    jobs = get_jobs()

    active_states = {"ACCEPTED", "IN_PROGRESS", "CANCELING", "CANCEL_PENDING"}
    active_jobs = [
        job for job in jobs
        if job.get("lifecycle-state", "").upper() in active_states
    ]

    if active_jobs:
        print("An OCI Resource Manager job is still active.")
        for job in active_jobs:
            print(
                job.get("operation"),
                job.get("lifecycle-state"),
                job.get("id")
            )
        stop("Waiting for the active job to finish.")

    plans = sorted(
        [j for j in jobs if job_operation(j) == "PLAN"],
        key=job_time
    )

    applies = sorted(
        [j for j in jobs if job_operation(j) == "APPLY"],
        key=job_time
    )

    latest_plan = plans[-1] if plans else None
    latest_apply = applies[-1] if applies else None

    # 3. Inspect the latest Apply result.
    if latest_apply:
        state = latest_apply.get("lifecycle-state", "").upper()

        if state == "SUCCEEDED":
            stop("The latest Apply succeeded. Check the OCI instance manually.")

        if state == "FAILED":
            print("Latest Apply failed. Checking whether it was an A1 capacity error.")

            if not is_capacity_failure(latest_apply):
                stop("Failure was not the recognised A1 capacity error. Manual review required.")

            print("Confirmed A1 capacity failure.")

            if MAX_APPLY_ATTEMPTS and len(applies) >= MAX_APPLY_ATTEMPTS:
                stop(f"Reached the maximum of {MAX_APPLY_ATTEMPTS} Apply attempts.")

        elif state != "FAILED":
            stop(f"Latest Apply has unexpected state: {state}")

    # 4. Decide whether a fresh Plan is needed.
    if latest_apply and (
        not latest_plan or job_time(latest_plan) <= job_time(latest_apply)
    ):
        create_plan()
        return

    if not latest_plan:
        create_plan()
        return

    plan_state = latest_plan.get("lifecycle-state", "").upper()

    if plan_state == "FAILED":
        stop("Terraform Plan failed. Manual review required.")

    if plan_state != "SUCCEEDED":
        stop(f"Latest Plan is not complete: {plan_state}")

    # 5. If Apply is enabled, do not use an old plan.
    if ENABLE_APPLY:
        created = datetime.fromisoformat(
            job_time(latest_plan).replace("Z", "+00:00")
        )
        age = datetime.now(timezone.utc) - created

        if age > timedelta(minutes=90):
            print("Plan is older than 90 minutes. Creating a fresh Plan.")
            create_plan()
            return

    validate_plan(latest_plan)

    if not ENABLE_APPLY:
        stop("Plan is valid, but Apply is disabled. No VM will be created.")

    # 6. Apply only the validated plan.
    if MAX_APPLY_ATTEMPTS and len(applies) >= MAX_APPLY_ATTEMPTS:
        stop(f"Reached the maximum of {MAX_APPLY_ATTEMPTS} Apply attempts.")

    create_apply(latest_plan)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}")
        sys.exit(1)
