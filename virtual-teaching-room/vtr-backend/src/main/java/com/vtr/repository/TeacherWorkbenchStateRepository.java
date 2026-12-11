package com.vtr.repository;

import com.vtr.entity.TeacherWorkbenchState;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Lock;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;

import javax.persistence.LockModeType;
import java.util.Optional;

public interface TeacherWorkbenchStateRepository extends JpaRepository<TeacherWorkbenchState, Long> {

    Optional<TeacherWorkbenchState> findByTeacherId(Long teacherId);

    /**
     * 结构化写接口用：锁住该教师的这一行，串行化「改 state_json + 重建镜像表」。
     * PUT /api/workbench/state 走 version 乐观锁，两条路径共用同一个 version 计数。
     */
    @Lock(LockModeType.PESSIMISTIC_WRITE)
    @Query("select s from TeacherWorkbenchState s where s.teacherId = :teacherId")
    Optional<TeacherWorkbenchState> findByTeacherIdForUpdate(@Param("teacherId") Long teacherId);
}
