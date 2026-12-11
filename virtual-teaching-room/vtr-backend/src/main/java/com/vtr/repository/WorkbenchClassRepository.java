package com.vtr.repository;

import com.vtr.entity.WorkbenchClass;
import org.springframework.data.jpa.repository.JpaRepository;

import java.util.List;
import java.util.Optional;

public interface WorkbenchClassRepository extends JpaRepository<WorkbenchClass, Long> {

    List<WorkbenchClass> findByTeacherIdOrderBySortOrderAscIdAsc(Long teacherId);

    Optional<WorkbenchClass> findByIdAndTeacherId(Long id, Long teacherId);

    Optional<WorkbenchClass> findByTeacherIdAndStateId(Long teacherId, String stateId);

    /** 跨教师查同名前端的 state_id：用于把「别人的 id」明确判成 403，而不是 404。 */
    List<WorkbenchClass> findByStateId(String stateId);

    long countByTeacherId(Long teacherId);

    void deleteByTeacherId(Long teacherId);
}
