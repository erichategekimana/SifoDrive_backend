"""
apps/lms/urls.py
=================
LMS URL routes — prefixed with /api/v1/lms/ in config/urls.py.

Endpoint summary:
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
COURSES
  GET   courses/                        Course catalogue (auth required)
  POST  courses/                        Create course  [Tutor+Admin]
  GET   courses/<id>/                   Course detail
  PATCH courses/<id>/                   Edit course    [Tutor+Admin]
  DELETE courses/<id>/                  Delete course  [Admin]
  POST  courses/<id>/publish/           Publish        [Admin]
  POST  courses/<id>/unpublish/         Unpublish      [Admin]
  GET   courses/<id>/stats/             Stats          [Tutor+Admin]
  GET   courses/<id>/modules/           Module list for course

MODULES
  POST  modules/                        Create module  [Tutor+Admin]
  GET   modules/<id>/                   Module detail
  PATCH modules/<id>/                   Edit module    [Tutor+Admin]
  DELETE modules/<id>/                  Delete module  [Admin]
  POST  modules/<id>/publish/           Publish        [Admin]
  POST  modules/<id>/unpublish/         Unpublish      [Admin]
  GET   modules/<id>/lessons/           Lesson list for module

LESSONS
  POST  lessons/                        Create lesson  [Tutor+Admin]
  GET   lessons/<id>/                   Lesson detail
  PATCH lessons/<id>/                   Edit lesson    [Tutor+Admin]
  DELETE lessons/<id>/                  Delete lesson  [Admin]
  GET   lessons/<id>/questions/         Quiz questions for lesson
  POST  lessons/<id>/questions/         Add question   [Tutor+Admin]
  DELETE lessons/<id>/questions/<qid>/  Remove question [Tutor+Admin]

ROAD SIGNS
  GET   road-signs/                     Sign reference browser
  POST  road-signs/                     Add sign       [Tutor+Admin]
  GET   road-signs/<id>/                Sign detail
  PATCH road-signs/<id>/                Edit sign      [Admin]

QUIZ QUESTIONS
  GET   questions/                      Question bank  [Student+]
  POST  questions/                      Create question [Tutor+Admin]
  GET   questions/<id>/                 Question detail [Student+]
  PATCH questions/<id>/                 Edit question  [Tutor+Admin]

PROGRESS
  GET   progress/                       My progress list
  POST  progress/complete/              Mark lesson complete  [Student]
  POST  progress/quiz/                  Record quiz attempt  [Student]
  GET   progress/summary/              Dashboard summary

BOOKMARKS
  GET   bookmarks/                      My bookmarks
  POST  bookmarks/                      Add bookmark
  DELETE bookmarks/<id>/                Remove bookmark
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
"""

from django.urls import path

from .views import (
    BookmarkCreateView,
    BookmarkDeleteView,
    BookmarkListView,
    CourseCreateView,
    CourseDeleteView,
    CourseDetailView,
    CourseHomepageView,
    CourseListView,
    CoursePublishView,
    CourseStatsView,
    CourseUnpublishView,
    CourseUpdateView,
    CurriculumCoursesListView,
    CurriculumCreateView,
    CurriculumDeleteView,
    CurriculumDetailView,
    CurriculumListView,
    CurriculumPublishView,
    CurriculumUnpublishView,
    CurriculumUpdateView,
    HelpTicketDetailView,
    HelpTicketFeedbackView,
    HelpTicketForwardView,
    HelpTicketListCreateView,
    HelpTicketStatusUpdateView,
    PublicInquiryCreateView,
    AdminPublicInquiryListUpdateView,
    SupportAssignableUsersView,
    LessonCreateView,
    LessonDeleteView,
    LessonDetailView,
    LessonListView,
    LessonContentListCreateView,
    LessonContentDetailView,
    LessonContentUpdateView,
    LessonContentDeleteView,
    LessonContentReorderView,
    LessonQuestionAddView,
    LessonQuestionListView,
    LessonQuestionRemoveView,
    LessonUpdateView,
    MarkLessonCompleteView,
    ModuleCreateView,
    ModuleDeleteView,
    ModuleDetailView,
    ModuleListView,
    ModulePublishView,
    ModuleUnpublishView,
    ModuleUpdateView,
    ProgressListView,
    ProgressSummaryView,
    QuizDetailUpdateDeleteView,
    QuizListCreateView,
    QuizPublishToggleView,
    QuizPublishGradesView,
    QuizSubmitView,
    QuizSubmissionListView,
    QuizSubmissionGradeView,
    QuizQuestionCreateView,
    QuizQuestionDetailView,
    QuizQuestionListView,
    QuizQuestionUpdateView,
    RecordQuizAttemptView,
    RoadSignCreateView,
    RoadSignDetailView,
    RoadSignListView,
    RoadSignUpdateView,
    SupportAnnouncementsView,
    SupportAnnouncementDetailView,
    AdminTutorsListView,
    AdminTutorCurriculaAssignmentView,
    AdminTutorCoursesAssignmentView,
    TutorAssignedCohortsListView,
    TutorCohortStudentsListView,
    TutorApproachingDeadlinesView,
    TutorCohortCoursesListView,
    TutorCohortModulesView,
    TutorCohortModuleReleaseUpdateView,
    TutorCohortQuizzesView,
    TutorCohortQuizScheduleView,
    TutorCohortQuizExtendView,
    TutorCohortActivitiesListCreateView,
    TutorCohortActivityDetailUpdateDeleteView,
    TutorCohortActivitySubmissionsListView,
    TutorCohortActivityGradeSubmissionView,
    TutorCohortActivityPublishGradesView,
    StudentCohortActivitiesListView,
    StudentCohortActivitySubmitView,
    CourseDiscussionListCreateView,
    DiscussionDetailView,
    DiscussionLockToggleView,
    DiscussionTopicLikeToggleView,
    DiscussionReplyCreateView,
    DiscussionReplyLikeToggleView,
    DiscussionReplyDeleteView,
    CourseRosterView,
    CourseGroupListCreateView,
    AllCourseGroupsListView,
    CourseGroupDetailView,
    CourseGroupJoinToggleView,
    CourseGroupMemberManageView,
    CourseGroupMessageCreateView,
)

app_name = "lms"

urlpatterns = [

    # ── Curricula ────────────────────────────────────────────────────────────
    path("curricula/",                          CurriculumListView.as_view(),        name="curriculum-list"),
    path("curricula/create/",                   CurriculumCreateView.as_view(),      name="curriculum-create"),
    path("curricula/<uuid:pk>/",                CurriculumDetailView.as_view(),      name="curriculum-detail"),
    path("curricula/<uuid:pk>/edit/",           CurriculumUpdateView.as_view(),      name="curriculum-update"),
    path("curricula/<uuid:pk>/delete/",         CurriculumDeleteView.as_view(),      name="curriculum-delete"),
    path("curricula/<uuid:pk>/publish/",        CurriculumPublishView.as_view(),     name="curriculum-publish"),
    path("curricula/<uuid:pk>/unpublish/",      CurriculumUnpublishView.as_view(),   name="curriculum-unpublish"),
    path("curricula/<uuid:pk>/courses/",        CurriculumCoursesListView.as_view(), name="curriculum-courses"),

    # ── Courses ──────────────────────────────────────────────────────────────
    path("courses/",                            CourseListView.as_view(),      name="course-list"),
    path("courses/create/",                     CourseCreateView.as_view(),    name="course-create"),
    path("courses/<uuid:pk>/",                  CourseDetailView.as_view(),    name="course-detail"),
    path("courses/<uuid:pk>/edit/",             CourseUpdateView.as_view(),    name="course-update"),
    path("courses/<uuid:pk>/delete/",           CourseDeleteView.as_view(),    name="course-delete"),
    path("courses/<uuid:pk>/publish/",          CoursePublishView.as_view(),   name="course-publish"),
    path("courses/<uuid:pk>/unpublish/",        CourseUnpublishView.as_view(), name="course-unpublish"),
    path("courses/<uuid:pk>/homepage/",         CourseHomepageView.as_view(),  name="course-homepage"),
    path("courses/<uuid:pk>/stats/",            CourseStatsView.as_view(),     name="course-stats"),
    path("courses/<uuid:course_id>/modules/",   ModuleListView.as_view(),      name="course-modules"),

    # ── Modules ──────────────────────────────────────────────────────────────
    path("modules/",                            ModuleCreateView.as_view(),    name="module-create"),
    path("modules/<uuid:pk>/",                  ModuleDetailView.as_view(),    name="module-detail"),
    path("modules/<uuid:pk>/edit/",             ModuleUpdateView.as_view(),    name="module-update"),
    path("modules/<uuid:pk>/delete/",           ModuleDeleteView.as_view(),    name="module-delete"),
    path("modules/<uuid:pk>/publish/",          ModulePublishView.as_view(),   name="module-publish"),
    path("modules/<uuid:pk>/unpublish/",        ModuleUnpublishView.as_view(), name="module-unpublish"),
    path("modules/<uuid:module_id>/lessons/",   LessonListView.as_view(),      name="module-lessons"),

    # ── Lessons ──────────────────────────────────────────────────────────────
    path("lessons/",                            LessonCreateView.as_view(),           name="lesson-create"),
    path("lessons/<uuid:pk>/",                  LessonDetailView.as_view(),           name="lesson-detail"),
    path("lessons/<uuid:pk>/edit/",             LessonUpdateView.as_view(),           name="lesson-update"),
    path("lessons/<uuid:pk>/delete/",           LessonDeleteView.as_view(),           name="lesson-delete"),
    path("lessons/<uuid:lesson_id>/questions/", LessonQuestionListView.as_view(),     name="lesson-questions"),
    path("lessons/<uuid:lesson_id>/questions/add/",   LessonQuestionAddView.as_view(),    name="lesson-question-add"),
    path("lessons/<uuid:lesson_id>/questions/<uuid:question_id>/remove/",
         LessonQuestionRemoveView.as_view(), name="lesson-question-remove"),

    # ── Lesson Contents (Multi-Content per Lesson) ───────────────────────────
    path("lessons/<uuid:lesson_id>/contents/",         LessonContentListCreateView.as_view(), name="lesson-contents"),
    path("lessons/<uuid:lesson_id>/contents/reorder/", LessonContentReorderView.as_view(),    name="lesson-contents-reorder"),
    path("contents/<uuid:pk>/",                        LessonContentDetailView.as_view(),     name="lesson-content-detail"),
    path("contents/<uuid:pk>/edit/",                   LessonContentUpdateView.as_view(),     name="lesson-content-update"),
    path("contents/<uuid:pk>/delete/",                 LessonContentDeleteView.as_view(),     name="lesson-content-delete"),

    # ── Road Signs ───────────────────────────────────────────────────────────
    path("road-signs/",            RoadSignListView.as_view(),   name="roadsign-list"),
    path("road-signs/create/",     RoadSignCreateView.as_view(), name="roadsign-create"),
    path("road-signs/<uuid:pk>/",  RoadSignDetailView.as_view(), name="roadsign-detail"),
    path("road-signs/<uuid:pk>/edit/", RoadSignUpdateView.as_view(), name="roadsign-update"),

    # ── Quiz Questions ───────────────────────────────────────────────────────
    path("questions/",            QuizQuestionListView.as_view(),   name="question-list"),
    path("questions/create/",     QuizQuestionCreateView.as_view(), name="question-create"),
    path("questions/<uuid:pk>/",  QuizQuestionDetailView.as_view(), name="question-detail"),
    path("questions/<uuid:pk>/edit/", QuizQuestionUpdateView.as_view(), name="question-update"),

    # ── Quizzes (Quiz Bank Engine) ───────────────────────────────────────────
    path("quizzes/",                  QuizListCreateView.as_view(),          name="quiz-list-create"),
    path("quizzes/<uuid:pk>/",        QuizDetailUpdateDeleteView.as_view(),  name="quiz-detail-update-delete"),
    path("quizzes/<uuid:pk>/publish/", QuizPublishToggleView.as_view(),      name="quiz-publish-toggle"),
    path("quizzes/<uuid:pk>/publish-grades/", QuizPublishGradesView.as_view(), name="quiz-publish-grades"),
    path("quizzes/<uuid:pk>/submit/", QuizSubmitView.as_view(),               name="quiz-submit"),
    path("quizzes/<uuid:pk>/submissions/", QuizSubmissionListView.as_view(), name="quiz-submissions"),
    path("quizzes/<uuid:pk>/submissions/<uuid:submission_id>/grade/", QuizSubmissionGradeView.as_view(), name="quiz-submission-grade"),

    # ── Student Progress ─────────────────────────────────────────────────────
    path("progress/",          ProgressListView.as_view(),        name="progress-list"),
    path("progress/complete/", MarkLessonCompleteView.as_view(),  name="progress-complete"),
    path("progress/quiz/",     RecordQuizAttemptView.as_view(),   name="progress-quiz"),
    path("progress/summary/",  ProgressSummaryView.as_view(),     name="progress-summary"),

    # ── Bookmarks ─────────────────────────────────────────────────────────────
    path("bookmarks/",            BookmarkListView.as_view(),   name="bookmark-list"),
    path("bookmarks/add/",        BookmarkCreateView.as_view(), name="bookmark-create"),
    path("bookmarks/<uuid:pk>/",  BookmarkDeleteView.as_view(), name="bookmark-delete"),

    # ── Support & Help Tickets ────────────────────────────────────────────────
    path("support/tickets/",                         HelpTicketListCreateView.as_view(),       name="support-tickets"),
    path("support/tickets/<uuid:id>/",               HelpTicketDetailView.as_view(),           name="support-ticket-detail"),
    path("support/tickets/<uuid:id>/forward/",       HelpTicketForwardView.as_view(),          name="support-ticket-forward"),
    path("support/tickets/<uuid:id>/status/",        HelpTicketStatusUpdateView.as_view(),     name="support-ticket-status"),
    path("support/tickets/<uuid:id>/feedback/",      HelpTicketFeedbackView.as_view(),         name="support-ticket-feedback"),
    path("support/assignable-users/",                SupportAssignableUsersView.as_view(),     name="support-assignable-users"),
    path("support/inquiries/",                       PublicInquiryCreateView.as_view(),        name="support-inquiries-create"),
    path("support/inquiries/admin/",                 AdminPublicInquiryListUpdateView.as_view(), name="support-inquiries-admin"),
    path("support/announcements/",                   SupportAnnouncementsView.as_view(),       name="support-announcements"),
    path("support/announcements/<uuid:pk>/",         SupportAnnouncementDetailView.as_view(),  name="support-announcement-detail"),

    # ── Training Admin: Tutor Assignments ─────────────────────────────────────
    path("admin/tutors/",                   AdminTutorsListView.as_view(),                name="admin-tutors-list"),
    path("admin/tutors/<uuid:tutor_id>/curricula/", AdminTutorCurriculaAssignmentView.as_view(), name="admin-tutor-curricula"),
    path("admin/tutors/<uuid:tutor_id>/courses/",   AdminTutorCoursesAssignmentView.as_view(),   name="admin-tutor-courses"),

    # ── Tutor LMS Studio: Cohort Material Controls ───────────────────────────
    path("tutor/cohorts/",                                              TutorAssignedCohortsListView.as_view(),        name="tutor-cohorts-list"),
    path("tutor/cohorts/<uuid:cohort_id>/students/",                    TutorCohortStudentsListView.as_view(),        name="tutor-cohort-students"),
    path("tutor/deadlines/",                                            TutorApproachingDeadlinesView.as_view(),       name="tutor-deadlines"),
    path("tutor/cohorts/<uuid:cohort_id>/courses/",                     TutorCohortCoursesListView.as_view(),          name="tutor-cohort-courses"),
    path("tutor/cohorts/<uuid:cohort_id>/courses/<uuid:course_id>/modules/", TutorCohortModulesView.as_view(),         name="tutor-cohort-modules"),
    path("tutor/cohorts/<uuid:cohort_id>/modules/<uuid:module_id>/release/", TutorCohortModuleReleaseUpdateView.as_view(), name="tutor-cohort-module-release"),
    path("tutor/cohorts/<uuid:cohort_id>/courses/<uuid:course_id>/quizzes/", TutorCohortQuizzesView.as_view(),         name="tutor-cohort-quizzes"),
    path("tutor/cohorts/<uuid:cohort_id>/quizzes/<uuid:quiz_id>/schedule/", TutorCohortQuizScheduleView.as_view(),   name="tutor-cohort-quiz-schedule"),
    path("tutor/cohorts/<uuid:cohort_id>/quizzes/<uuid:quiz_id>/extend/",   TutorCohortQuizExtendView.as_view(),       name="tutor-cohort-quiz-extend"),

    # ── Cohort Activities & Submissions ──────────────────────────────────────
    path("tutor/cohorts/<uuid:cohort_id>/activities/",                  TutorCohortActivitiesListCreateView.as_view(),        name="tutor-cohort-activities"),
    path("tutor/cohorts/<uuid:cohort_id>/activities/<uuid:activity_id>/", TutorCohortActivityDetailUpdateDeleteView.as_view(), name="tutor-cohort-activity-detail"),
    path("tutor/cohorts/<uuid:cohort_id>/activities/<uuid:activity_id>/submissions/", TutorCohortActivitySubmissionsListView.as_view(), name="tutor-cohort-activity-submissions"),
    path("tutor/cohorts/<uuid:cohort_id>/activities/<uuid:activity_id>/submissions/<uuid:submission_id>/grade/", TutorCohortActivityGradeSubmissionView.as_view(), name="tutor-cohort-activity-grade"),
    path("tutor/cohorts/<uuid:cohort_id>/activities/<uuid:activity_id>/publish-grades/", TutorCohortActivityPublishGradesView.as_view(), name="tutor-cohort-activity-publish-grades"),
    path("cohorts/<uuid:cohort_id>/activities/",                       StudentCohortActivitiesListView.as_view(),            name="student-cohort-activities"),
    path("cohorts/activities/",                                        StudentCohortActivitiesListView.as_view(),            name="student-cohort-activities-all"),
    path("cohorts/<uuid:cohort_id>/activities/<uuid:activity_id>/submit/", StudentCohortActivitySubmitView.as_view(),       name="student-cohort-activity-submit"),

    # ── Course Discussions & Moderation ──────────────────────────────────────
    path("courses/<uuid:course_id>/discussions/",                       CourseDiscussionListCreateView.as_view(),    name="course-discussions-list-create"),
    path("discussions/<uuid:topic_id>/",                                DiscussionDetailView.as_view(),              name="discussion-detail"),
    path("discussions/<uuid:topic_id>/toggle-lock/",                    DiscussionLockToggleView.as_view(),          name="discussion-toggle-lock"),
    path("discussions/<uuid:topic_id>/toggle-like/",                    DiscussionTopicLikeToggleView.as_view(),      name="discussion-toggle-like"),
    path("discussions/<uuid:topic_id>/replies/",                        DiscussionReplyCreateView.as_view(),         name="discussion-reply-create"),
    path("discussions/<uuid:topic_id>/replies/<uuid:reply_id>/toggle-like/", DiscussionReplyLikeToggleView.as_view(), name="discussion-reply-toggle-like"),
    path("discussions/<uuid:topic_id>/replies/<uuid:reply_id>/",        DiscussionReplyDeleteView.as_view(),         name="discussion-reply-delete"),

    # ── Course People: Roster & Collaborative Groups & Group Chat ───────────
    path("courses/<uuid:course_id>/roster/",                           CourseRosterView.as_view(),                  name="course-roster"),
    path("courses/<uuid:course_id>/groups/",                           CourseGroupListCreateView.as_view(),         name="course-groups-list-create"),
    path("groups/",                                                     AllCourseGroupsListView.as_view(),           name="all-course-groups-list"),
    path("groups/<uuid:group_id>/",                                     CourseGroupDetailView.as_view(),             name="course-group-detail"),
    path("groups/<uuid:group_id>/toggle-join/",                         CourseGroupJoinToggleView.as_view(),         name="course-group-toggle-join"),
    path("groups/<uuid:group_id>/members/",                             CourseGroupMemberManageView.as_view(),       name="course-group-members"),
    path("groups/<uuid:group_id>/members/<uuid:user_id>/",               CourseGroupMemberManageView.as_view(),       name="course-group-member-remove"),
    path("groups/<uuid:group_id>/messages/",                            CourseGroupMessageCreateView.as_view(),      name="course-group-message-create"),
]

