package com.vtr.repository;

import com.vtr.entity.QuizAnswer;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import java.util.List;
import java.util.Optional;

public interface QuizAnswerRepository extends JpaRepository<QuizAnswer, Long> {
    List<QuizAnswer> findByAttemptIdOrderByIdAsc(Long attemptId);
    List<QuizAnswer> findByReviewStatusOrderByAnsweredAtAsc(String reviewStatus);
    Optional<QuizAnswer> findByAttemptIdAndQuestionId(Long attemptId, Long questionId);

    /** 用于考试成绩统计：按题目 + 考试聚合所有学生的答案。 */
    @Query("select a from QuizAnswer a where a.questionId = :questionId and exists (select 1 from QuizAttempt at where at.id = a.attemptId and at.quizId = :examId)")
    List<QuizAnswer> findByQuestionIdAndExamId(@Param("questionId") Long questionId, @Param("examId") Long examId);
}
