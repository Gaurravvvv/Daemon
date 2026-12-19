import uuid
from typing import List

from services.storage import attach_presigned_urls, storage


class TaskSplitter:
    @staticmethod
    def partition_job(job_id: str, raw_data_url: str, job_type: str, parameters: dict, split_count: int, compute_mode: str = "cpu_only") -> List[dict]:
        """
        Splits a job into multiple micro-tasks.
        Each task carries the compute_mode so workers can check eligibility.
        """
        tasks = []
        for i in range(split_count):
            task_id = f"{job_id}-task-{uuid.uuid4().hex[:6]}"
            task = {
                "job_id": job_id,
                "task_id": task_id,
                "job_type": job_type,
                "raw_data_url": raw_data_url,
                "chunk_index": i,
                "total_chunks": split_count,
                "compute_mode": compute_mode,
                "retry_count": 0,
                "parameters": parameters
            }
            tasks.append(attach_presigned_urls(task, storage))
            
        return tasks
