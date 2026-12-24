from django.db import models

class SavedProject(models.Model):
    user_id = models.IntegerField(db_index=True)
    work_id = models.IntegerField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user_id", "work_id"], name="buyer_saved_project_once")]
        ordering = ["-created_at"]


class SavedSearch(models.Model):
    user_id = models.IntegerField(db_index=True)
    name = models.CharField(max_length=80)
    query = models.CharField(max_length=255, blank=True)
    sort = models.CharField(max_length=16, default="newest")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]


class ProjectActivity(models.Model):
    work_id = models.IntegerField(db_index=True)
    actor_user_id = models.IntegerField(null=True, blank=True)
    actor_role = models.CharField(max_length=16, blank=True)
    event_type = models.CharField(max_length=32)
    detail = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at"]
